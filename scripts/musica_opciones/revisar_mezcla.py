"""Local, read-only audit of final stems, music origin and the actual AAC export.

No remote calls, playback, inference, synthesis or perceptual approval. The report
binds measurements to file hashes. CLI exit 2 means a technical blocker.
"""
from pathlib import Path
import argparse
import math
from fractions import Fraction
import numpy as np

try:
    from . import usar_track as mixer
    from ._audio import ffmpeg, measure, probe, read, sha, write
except ImportError:
    import usar_track as mixer
    from _audio import ffmpeg, measure, probe, read, sha, write

SR=mixer.SR


def stream_seconds(stream):
    """Never infer the AAC length from the video/container length."""
    value=stream.get('duration')
    if value in (None,'N/A'):
        value=float(stream['duration_ts'])*float(Fraction(stream['time_base']))
    seconds=float(value)
    if not math.isfinite(seconds) or seconds<=0:raise ValueError('Stream duration is invalid')
    return seconds


DEFAULT_POLICY={
    'require_narration_coverage':True,
    'minimum_narration_coverage':.70,
    'minimum_last_voice_fraction':.90,
    'presence_gate_dbfs':-45.,
    'minimum_region_activity_fraction':.20,
    'voice_activity_gate_dbfs':-32.,
    'voice_band_activity_gate_dbfs':-42.,
    'minimum_voice_lead_p10_db':10.,
    'minimum_voice_lead_median_db':14.,
    'encoded_lufs_min':-18.,
    'encoded_lufs_max':-13.,
    'encoded_true_peak_max_dbtp':-2.,
    'aac_min_snr_db':20.,
    'aac_min_correlation':.98,
    'aac_gain_tolerance_db':.5,
    'aac_max_bad_window_fraction':.05,
    'aac_max_bad_run_seconds':.40,
    'music_max_relative_residual':.04,
    'music_max_bad_window_fraction':.01,
    'music_max_bad_run_seconds':.06,
}


def _policy(overrides):
    values={**DEFAULT_POLICY,**(overrides or {})}
    unknown=set(values)-set(DEFAULT_POLICY)
    if unknown:raise ValueError('Unknown audio policy keys: '+', '.join(sorted(unknown)))
    if not isinstance(values['require_narration_coverage'],bool):raise ValueError('require_narration_coverage must be boolean')
    for key,value in values.items():
        if key=='require_narration_coverage':continue
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value):
            raise ValueError(f'Audio policy {key} must be a finite number')
    for key in ('minimum_narration_coverage','minimum_last_voice_fraction','minimum_region_activity_fraction',
                'aac_min_correlation','aac_max_bad_window_fraction','music_max_bad_window_fraction'):
        if not 0<=values[key]<=1:raise ValueError(f'Audio policy {key} must be in0..1')
    if values['encoded_lufs_min']>=values['encoded_lufs_max']:raise ValueError('Invalid loudness range')
    for key in ('aac_gain_tolerance_db','aac_max_bad_run_seconds','music_max_relative_residual','music_max_bad_run_seconds'):
        if values[key]<=0:raise ValueError(f'Audio policy {key} must be positive')
    return values


def _runs(windows):
    longest=0.;current=0.;previous_end=None
    for window in windows:
        if window['bad']:
            current=(current if previous_end is not None and abs(window['start']-previous_end)<1/SR else 0)+window['end']-window['start']
            longest=max(longest,current)
        else:current=0.
        previous_end=window['end']
    return longest


def _block(report,code,message,**details):
    report['blockers'].append({'code':code,'message':message,**details})


def narration_presence(voice,regions,seconds,document,policy):
    """EDL coverage plus measured signal presence, so padded silence is not voice."""
    hop=round(.05*SR)
    frames=[]
    for start in range(0,len(voice),hop):
        part=voice[start:start+hop]
        level=20*math.log10(max(float(np.sqrt(np.mean(part.astype(float)**2))),1e-12))
        frames.append({'start':start/SR,'end':min(len(voice),start+hop)/SR,'dbfs':level,
                       'active':level>=policy['presence_gate_dbfs']})
    active=[frame for frame in frames if frame['active']]
    last_active=max((frame['end'] for frame in active),default=0.)
    coverage=sum(region['end']-region['start'] for region in regions)/seconds
    region_evidence=[]
    for region in regions:
        active_time=sum(max(0,min(region['end'],frame['end'])-max(region['start'],frame['start'])) for frame in active)
        region_evidence.append({**region,'active_seconds':active_time,'active_fraction':active_time/(region['end']-region['start'])})
    pauses=document.get('intentional_pauses',[]) if isinstance(document,dict) else []
    valid_pauses=[]
    for pause in pauses:
        if not isinstance(pause,dict):continue
        try:start=float(pause['start']);end=float(pause['end'])
        except (KeyError,TypeError,ValueError):continue
        reason=pause.get('reason')
        if (not isinstance(reason,str) or not reason.strip() or not math.isfinite(start) or not math.isfinite(end)
                or not 0<=start<end<=seconds+1/SR):continue
        if any(start<region['end']-1/SR and end>region['start']+1/SR for region in regions):continue
        valid_pauses.append({'start':start,'end':end,'reason':reason})
    last_region=max((region['end'] for region in regions),default=0.)
    tail_pause=next((pause for pause in valid_pauses if pause['end']>=seconds-1/SR
                    and pause['start']<=last_region+.05 and last_active>=pause['start']-.30),None)
    return {'region_coverage_fraction':coverage,'region_seconds':coverage*seconds,'clock_seconds':seconds,
            'last_region_end':last_region,'last_detected_voice_end':last_active,
            'last_detected_voice_fraction':last_active/seconds,'measured_active_seconds':sum(f['end']-f['start'] for f in active),
            'presence_gate_dbfs':policy['presence_gate_dbfs'],'presence_window_ms':50,
            'regions':region_evidence,'explicit_final_pause':tail_pause,'valid_intentional_pauses':valid_pauses,
            'coverage_passed':coverage>=policy['minimum_narration_coverage'],
            'tail_passed':bool(tail_pause) or (last_region>=seconds*policy['minimum_last_voice_fraction'] and last_active>=seconds*policy['minimum_last_voice_fraction'])}


def compare_encoded_mix(expected,encoded,policy):
    """No time alignment or gain correction is applied to hide export mistakes."""
    count=min(len(expected),len(encoded));windows=[];hop=round(.2*SR)
    for start in range(0,count,hop):
        x=expected[start:min(count,start+hop)].astype(float).reshape(-1)
        y=encoded[start:min(count,start+hop)].astype(float).reshape(-1)
        power=float(np.mean(x*x));other=float(np.mean(y*y))
        if power<1e-10:
            windows.append({'start':start/SR,'end':min(count,start+hop)/SR,'silent_reference':True,
                            'encoded_rms_dbfs':10*math.log10(max(other,1e-24)),'bad':other>1e-8})
            continue
        residual=float(np.mean((y-x)**2));dot=float(np.mean(x*y))
        correlation=dot/math.sqrt(max(power*other,1e-24))
        gain_db=20*math.log10(max(dot/power,1e-12))
        snr=10*math.log10(power/max(residual,1e-24))
        bad=(snr<policy['aac_min_snr_db'] or correlation<policy['aac_min_correlation'] or abs(gain_db)>policy['aac_gain_tolerance_db'])
        windows.append({'start':start/SR,'end':min(count,start+hop)/SR,'snr_db':snr,
                        'correlation':correlation,'fitted_gain_db_for_measurement_only':gain_db,'bad':bool(bad)})
    bad_fraction=sum(window['bad'] for window in windows)/max(len(windows),1)
    bad_run=_runs(windows)
    # AAC may decode one padded final frame, but it must not truncate the clock
    # or append audible content. The MP4 stream duration is checked separately.
    extra=encoded[len(expected):]
    padding_rms=float(np.sqrt(np.mean(extra.astype(float)**2))) if len(extra) else 0.
    length_ok=len(encoded)>=len(expected) and len(encoded)-len(expected)<=2048
    padding_ok=padding_rms<=1e-4
    return {'method':'Direct sample-clock comparison to voice+music; no seek, correlation alignment, level normalization or resampling beyond fixed48k stereo decode.',
            'window_ms':200,'expected_samples':len(expected),'decoded_samples':len(encoded),
            'trailing_padding_rms':padding_rms,'length_passed':length_ok,'padding_passed':padding_ok,
            'bad_window_fraction':bad_fraction,'longest_bad_run_seconds':bad_run,'windows':windows,
            'passed':bool(length_ok and padding_ok and windows and bad_fraction<=policy['aac_max_bad_window_fraction']
                          and bad_run<policy['aac_max_bad_run_seconds'])}


def compare_music_origin(source,music,fade_out_seconds,policy):
    """Fit only smooth scalar gain at the SAME clock; detect cuts, seeks and loops.

    A linear gain within20ms accommodates sidechain ramps. A positive gain cannot
    explain a changed waveform. Quiet/unobservable source windows are reported.
    """
    hop=round(.02*SR);windows=[];quiet=0;fade_start=len(music)/SR-fade_out_seconds
    for start in range(0,len(music),hop):
        x=source[start:start+hop].astype(float);y=music[start:start+hop].astype(float)
        end=(start+len(y))/SR
        source_rms=float(np.sqrt(np.mean(x*x)))
        music_rms=float(np.sqrt(np.mean(y*y)))
        if source_rms<1e-5:
            quiet+=1
            windows.append({'start':start/SR,'end':end,'source_quiet':True,'bad':music_rms>1e-5})
            continue
        if music_rms<1e-7:
            windows.append({'start':start/SR,'end':end,'unexpected_mute':start/SR<fade_start,
                            'bad':start/SR<fade_start})
            continue
        times=np.linspace(-.5,.5,len(x))[:,None]
        basis=np.column_stack((x.reshape(-1),(x*times).reshape(-1)))
        coefficients=np.linalg.lstsq(basis,y.reshape(-1),rcond=None)[0]
        predicted=(basis@coefficients).reshape(y.shape)
        relative=float(np.sqrt(np.mean((predicted-y)**2)))/music_rms
        positive=coefficients[0]>=0 and coefficients[0]-abs(coefficients[1])*.5>=-1e-7
        windows.append({'start':start/SR,'end':end,'relative_residual':relative,
                        'center_gain':float(coefficients[0]),'gain_slope_per_window':float(coefficients[1]),
                        'bad':bool(not positive or relative>policy['music_max_relative_residual'])})
    bad_fraction=sum(window['bad'] for window in windows)/max(len(windows),1)
    bad_run=_runs(windows)
    return {'method':'Same-clock original prefix versus final music,20ms positive linear-gain fits; waveform is never shifted or reordered.',
            'window_ms':20,'source_quiet_windows':quiet,'bad_window_fraction':bad_fraction,
            'longest_bad_run_seconds':bad_run,'windows':windows,
            'passed':bool(windows and quiet<len(windows) and bad_fraction<=policy['music_max_bad_window_fraction']
                          and bad_run<policy['music_max_bad_run_seconds'])}


def _source_prefix(path,count):
    raw=ffmpeg('-v','error','-i',path,'-vn','-af',f'aresample={SR},atrim=start_sample=0:end_sample={count}',
               '-ac','2','-f','f32le','-').stdout
    return np.frombuffer(raw,'<f4').reshape(-1,2).copy()


def _narration_waveform(source,rendered):
    """Fixed-clock5ms fits allow smooth peak control, never a seek or time stretch."""
    windows=[];hop=round(.005*SR)
    for start in range(0,len(source),hop):
        x=source[start:start+hop].astype(float);y=rendered[start:start+hop].astype(float)
        sx=float(np.sqrt(np.mean(x*x)));sy=float(np.sqrt(np.mean(y*y)))
        if sx<1e-6:
            windows.append({'start':start/SR,'end':(start+len(x))/SR,'source_quiet':True,'bad':sy>1e-4});continue
        times=np.linspace(-.5,.5,len(x))[:,None]
        basis=np.column_stack((x.reshape(-1),(x*times).reshape(-1)))
        coefficients=np.linalg.lstsq(basis,y.reshape(-1),rcond=None)[0]
        predicted=(basis@coefficients).reshape(y.shape)
        residual=float(np.sqrt(np.mean((predicted-y)**2)))/max(sy,1e-12)
        correlation=float(np.mean(x*y))/max(sx*sy,1e-24)
        positive=coefficients[0]>1e-3 and coefficients[0]-abs(coefficients[1])*.5>=-1e-6
        bad=not positive or residual>.15 or correlation<.985
        windows.append({'start':start/SR,'end':(start+len(x))/SR,'relative_residual':residual,
                        'correlation':correlation,'gain':float(coefficients[0]),'bad':bool(bad)})
    fraction=sum(window['bad'] for window in windows)/max(1,len(windows));run=_runs(windows)
    return {'window_ms':5,'maximum_relative_residual':.15,'minimum_correlation':.985,
            'bad_window_fraction':fraction,'longest_bad_run_seconds':run,'windows':windows,
            'passed':bool(windows and fraction<=.01 and run<.02)}


def validate_authorized_narration(*,voice_path,voice_regions_path,narration_source_path,narration_manifest_path):
    """Bind every final voice block to the authorized original PCM, exactly once.

    Reordering and inserting silence are permitted. Source intervals and block
    lengths are fixed by the host narrator manifest, not by model-written EDL.
    """
    report={'passed':False,'blockers':[],'blocks':[],
            'method':'All authorized IDs exactly once; source intervals from host manifest; unchanged sample clock with5ms positive linear-gain comparisons.',
            'perceptual_listening':False}
    try:
        document=read(voice_regions_path);manifest=read(narration_manifest_path)
        source_hash=sha(narration_source_path)
        report['source_sha256']=source_hash;report['manifest_sha256']=sha(narration_manifest_path)
        if manifest.get('status')!='complete' or manifest.get('audio_sha256')!=source_hash:
            _block(report,'narration_source_identity_mismatch','Authorized narration does not match its host manifest');return report
        for key in ('source_sha256','source_audio_sha256'):
            if isinstance(document,dict) and document.get(key) not in (None,source_hash):
                _block(report,'narration_edl_source_mismatch','Voice EDL names a different original narration',field=key)
        source=mixer.pcm(narration_source_path);voice=mixer.pcm(voice_path)
        if not np.isfinite(source).all() or not np.isfinite(voice).all():raise ValueError('Narration contains nonfinite PCM samples')
        originals=manifest.get('blocks');placed=document.get('blocks') if isinstance(document,dict) else document
        if not isinstance(originals,list) or not originals or not isinstance(placed,list) or not placed:
            raise ValueError('Narration requires nonempty host and EDL blocks')
        original_ids=[block.get('id') for block in originals];placed_ids=[block.get('id') for block in placed]
        if (any(not isinstance(key,str) or not key for key in original_ids+placed_ids)
                or len(set(original_ids))!=len(original_ids) or len(set(placed_ids))!=len(placed_ids)
                or set(original_ids)!=set(placed_ids)):
            _block(report,'narration_blocks_mismatch','Final narration must contain every authorized block exactly once',
                   original_ids=original_ids,placed_ids=placed_ids);return report
        regions=mixer.load_voice_regions(voice_regions_path,len(voice)/SR)
        by_id={block['id']:block for block in originals};allowed=np.zeros(len(voice),dtype=bool)
        source_intervals=[]
        for block,region in zip(placed,regions):
            original=by_id[block['id']]
            a=float(original['start_seconds']);b=float(original['end_seconds'])
            if not all(math.isfinite(value) for value in (a,b)) or not 0<=a<b<=len(source)/SR+1/SR:
                raise ValueError('Authorized source interval is invalid')
            if any(max(a,start)<min(b,end)-1/SR for start,end in source_intervals):raise ValueError('Authorized source blocks overlap')
            source_intervals.append((a,b))
            declared_start=float(block.get('source_start',a));declared_end=float(block.get('source_end',b))
            if (not math.isfinite(declared_start) or not math.isfinite(declared_end)
                    or abs(declared_start-a)>1/SR or abs(declared_end-b)>1/SR
                    or block.get('speed',1)!=1 or block.get('playback_rate',1)!=1):
                _block(report,'narration_source_trim_or_speed','EDL trims or retimes an authorized narration block',region=block['id']);continue
            if 'text' in block and ' '.join(str(block['text']).split())!=' '.join(str(original.get('text','')).split()):
                _block(report,'narration_text_mismatch','EDL text differs from the authorized block',region=block['id'])
            first=round(region['start']*SR);last=round(region['end']*SR)
            original_audio=source[round(a*SR):round(b*SR)]
            if last-first!=len(original_audio):
                _block(report,'narration_block_duration_mismatch','Final block length differs from the full authorized source block',region=block['id'],
                       expected_samples=len(original_audio),actual_samples=last-first);continue
            # Allow5ms of resampling/limiter filter ringing at boundaries, but
            # no extra speech outside the placed authorized blocks.
            allowed[max(0,first-round(.005*SR)):min(len(voice),last+round(.005*SR))]=True
            comparison=_narration_waveform(original_audio,voice[first:last])
            report['blocks'].append({'id':block['id'],'source_start':a,'source_end':b,
                                     'start':region['start'],'end':region['end'],**comparison})
            if not comparison['passed']:
                _block(report,'narration_waveform_mismatch','Final voice differs from the authorized block under bounded gain/peak-control tolerance',
                       region=block['id'],bad_fraction=comparison['bad_window_fraction'],longest_bad_run=comparison['longest_bad_run_seconds'])
        outside=voice.copy();outside[allowed]=0;unexpected=[];hop=round(.02*SR)
        for start in range(0,len(outside),hop):
            level=float(np.sqrt(np.mean(outside[start:start+hop].astype(float)**2)))
            if level>1e-3:unexpected.append({'start':start/SR,'end':min(len(outside),start+hop)/SR,'rms_dbfs':20*math.log10(level)})
        report['unexpected_voice_windows']=unexpected
        if unexpected:_block(report,'narration_outside_authorized_blocks','Voice stem contains signal outside authorized placed blocks',windows=unexpected)
    except (ValueError,KeyError,TypeError,IndexError,OSError,RuntimeError) as error:
        _block(report,'narration_authorization_error',str(error))
    report['passed']=not report['blockers']
    return report


def audit_mix(*,voice_path,music_path,export_path,voice_regions_path,music_source_path,music_manifest_path,policy=None,
              narration_source_path=None,narration_manifest_path=None):
    """Return JSON-safe evidence; failed inputs/measurements block, never pass open.

    voice_path=None and voice_regions_path=None represent music-only content.
    That mode needs require_narration_coverage=False. No input is modified.
    """
    settings=_policy(policy)
    report={'schema_version':1,'review_type':'local_audio_measurements','passed':False,'blockers':[],'warnings':[],
            'policy':settings,'inputs':{},'checks':{},'perceptual_listening':False,'remote_inference':False,
            'limitations':['Measurements do not establish spoken content, naturalness, musical genre, intelligibility or perceptual approval.',
                           'Music origin is checked against observable waveform under scalar gain; silence and repeated identical source passages cannot identify a unique musical position.']}
    paths={'voice':voice_path,'music':music_path,'export':export_path,'voice_regions':voice_regions_path,
           'music_source':music_source_path,'music_manifest':music_manifest_path}
    if narration_source_path is not None or narration_manifest_path is not None:
        paths.update(narration_source=narration_source_path,narration_manifest=narration_manifest_path)
    for name,value in paths.items():
        if value is None and name in ('voice','voice_regions'):continue
        if value is None or not Path(value).is_file():
            _block(report,'input_missing',f'Missing required {name} file',input=name);continue
        path=Path(value)
        report['inputs'][name]={'path':str(path.resolve()),'sha256':sha(path),'bytes':path.stat().st_size}
    if report['blockers']:return report
    if narration_source_path is not None and (voice_path is None or voice_regions_path is None):
        _block(report,'authorized_voice_inputs_missing','Authorized narrator audit requires a real final voice stem and EDL');return report
    try:
        info=probe(export_path);audio=[stream for stream in info['streams'] if stream.get('codec_type')=='audio']
        videos=[stream for stream in info['streams'] if stream.get('codec_type')=='video']
        if len(audio)!=1 or audio[0].get('codec_name')!='aac':
            _block(report,'export_audio_stream_invalid','Export must contain exactly one AAC audio stream');return report
        clock=videos[0] if videos else audio[0]
        seconds=stream_seconds(clock);count=round(seconds*SR)
        if not math.isfinite(seconds) or count<=0:raise ValueError('Invalid export duration')
        report['clock_seconds']=seconds
        if not videos:report['warnings'].append({'code':'audio_only_export','message':'No video stream; the audit uses the AAC stream clock.'})
        manifest=read(music_manifest_path);music=mixer.pcm(music_path)
        voice=mixer.pcm(voice_path) if voice_path is not None else np.zeros_like(music)
        if len(music)!=count or len(voice)!=count:
            _block(report,'stem_duration_mismatch','Final stems must cover the exact export clock',expected_samples=count,
                   voice_samples=len(voice),music_samples=len(music));return report
        audio_seconds=stream_seconds(audio[0])
        if abs(audio_seconds-seconds)>.05:_block(report,'export_audio_duration_mismatch','AAC and picture durations differ by more than50ms',audio_seconds=audio_seconds)
        regions=[];document={}
        if voice_path is not None:
            if voice_regions_path is None:_block(report,'voice_regions_missing','A voice stem needs final timeline regions')
            else:
                document=read(voice_regions_path);regions=mixer.load_voice_regions(voice_regions_path,seconds)
                if narration_source_path is not None or narration_manifest_path is not None:
                    authorized=validate_authorized_narration(voice_path=voice_path,voice_regions_path=voice_regions_path,
                        narration_source_path=narration_source_path,narration_manifest_path=narration_manifest_path)
                    report['checks']['authorized_narration']=authorized
                    report['blockers'].extend(authorized['blockers'])
                declared=manifest.get('voice_regions',{}).get('sha256')
                if declared and declared!=report['inputs']['voice_regions']['sha256']:
                    _block(report,'voice_edl_identity_mismatch','Voice EDL does not match the mixing manifest')
                presence=narration_presence(voice,regions,seconds,document,settings)
                report['checks']['narration_presence']=presence
                if settings['require_narration_coverage']:
                    if not presence['coverage_passed']:_block(report,'narration_coverage_low','Narrator regions cover too little of the final clock',coverage=presence['region_coverage_fraction'])
                    if not presence['tail_passed']:_block(report,'narration_finishes_early','Narrator finishes before the final portion without a documented final pause',last_voice_end=presence['last_detected_voice_end'])
                for region in presence['regions']:
                    if region['active_fraction']<settings['minimum_region_activity_fraction']:
                        _block(report,'voice_region_mostly_silent','EDL region contains too little measured voice',region=region)
                separation=mixer.voice_music_separation(voice,music,regions,gate_dbfs=settings['voice_activity_gate_dbfs'],
                                                       band_gate_dbfs=settings['voice_band_activity_gate_dbfs'],target_db=settings['minimum_voice_lead_p10_db'])
                report['checks']['voice_music_separation']=separation
                for block in separation['blocks']:
                    for band,values in block['statistics'].items():
                        if values is None:_block(report,'voice_separation_unmeasurable','No active windows for voice/music measurement',region=block['id'],band=band)
                        elif values['p10']<settings['minimum_voice_lead_p10_db'] or values['median']<settings['minimum_voice_lead_median_db']:
                            _block(report,'voice_music_masking','Voice/music separation misses the configured statistical margin',region=block['id'],band=band,statistics=values)
        elif settings['require_narration_coverage']:
            _block(report,'narrator_missing','Narrator mode requires a real final voice stem and EDL')
        else:report['checks']['narration_presence']={'applicable':False,'reason':'Music-only mode explicitly selected; no synthetic silent voice file required.'}
        edit=manifest.get('music_edit',{})
        expected={'in_seconds':0,'decoded_start_sample':0,'speed':1,'loops':0,'internal_cuts':0,'equalization':False}
        metadata_errors=[key for key,value in expected.items() if key not in edit or edit[key]!=value]
        if not math.isfinite(float(edit.get('out_seconds',-1))) or abs(float(edit.get('out_seconds',-1))-seconds)>1/SR:metadata_errors.append('out_seconds')
        if manifest.get('track_sha256')!=report['inputs']['music_source']['sha256']:metadata_errors.append('track_sha256')
        if metadata_errors:_block(report,'music_provenance_invalid','Music source identity or continuous-prefix declarations are missing or inconsistent',fields=metadata_errors)
        fade=float(edit.get('fade_out_seconds',0))
        if not math.isfinite(fade) or not 0<=fade<=1:raise ValueError('Music fade must be in0..1second')
        source=_source_prefix(music_source_path,count)
        if len(source)!=count:_block(report,'music_source_too_short','Original song cannot cover the final clock without padding or looping')
        else:
            continuity=compare_music_origin(source,music,fade,settings);report['checks']['music_continuity']=continuity
            if not continuity['passed']:_block(report,'music_not_continuous','Music stem differs from the original prefix under smooth positive gain',bad_fraction=continuity['bad_window_fraction'],longest_bad_run=continuity['longest_bad_run_seconds'])
        expected_mix=voice.astype(float)+music
        if float(np.max(np.abs(expected_mix)))>=1:_block(report,'stem_sum_clips','Sum of final stems clips before AAC encoding')
        encoded=mixer.pcm(export_path)
        comparison=compare_encoded_mix(expected_mix,encoded,settings);report['checks']['encoded_mix_match']=comparison
        if not comparison['passed']:_block(report,'encoded_mix_mismatch','Exported AAC does not match the supplied final stems within codec tolerances',bad_fraction=comparison['bad_window_fraction'],longest_bad_run=comparison['longest_bad_run_seconds'])
        loudness=measure(export_path);report['checks']['encoded_loudness']=loudness
        if not settings['encoded_lufs_min']<=float(loudness['input_i'])<=settings['encoded_lufs_max']:
            _block(report,'encoded_loudness_out_of_range','Measured AAC loudness is outside configured limits',lufs=float(loudness['input_i']))
        if float(loudness['input_tp'])>=settings['encoded_true_peak_max_dbtp']:
            _block(report,'encoded_peak_exceeded','Measured AAC true peak exceeds the configured ceiling',true_peak_dbtp=float(loudness['input_tp']))
        for name,evidence in report['inputs'].items():
            if sha(paths[name])!=evidence['sha256']:_block(report,'input_changed_during_review','An input changed while it was being reviewed',input=name)
    except (ValueError,KeyError,TypeError,IndexError,OSError,RuntimeError) as error:
        _block(report,'audio_audit_error',str(error))
    report['passed']=not report['blockers']
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--voice',type=Path)
    parser.add_argument('--voice-regions',type=Path)
    parser.add_argument('--narration-source',type=Path,help='Host-authorized original narrator WAV; use together with --narration-manifest.')
    parser.add_argument('--narration-manifest',type=Path,help='Host narrator.json defining every original block and source hash.')
    for name in ('music','export','music-source','music-manifest','report'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--policy',type=Path,help='JSON object overriding DEFAULT_POLICY; use require_narration_coverage:false for source voice/music-only.')
    args=parser.parse_args(argv)
    if args.report.exists():parser.error('Report must be new; do not overwrite evidence')
    try:
        result=audit_mix(voice_path=args.voice,music_path=args.music,export_path=args.export,voice_regions_path=args.voice_regions,
                         music_source_path=args.music_source,music_manifest_path=args.music_manifest,policy=read(args.policy) if args.policy else None,
                         narration_source_path=args.narration_source,narration_manifest_path=args.narration_manifest)
    except ValueError as error:parser.error(str(error))
    args.report.parent.mkdir(parents=True,exist_ok=True);write(args.report,result)
    print({'report':str(args.report.resolve()),'passed':result['passed'],'blockers':[b['code'] for b in result['blockers']],
           'perceptual_listening':False})
    return 0 if result['passed'] else 2


if __name__=='__main__':raise SystemExit(main())
