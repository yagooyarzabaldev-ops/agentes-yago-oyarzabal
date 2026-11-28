"""Use an authorized local track from decoded sample zero with gentle voice ducking.

Usage: python scripts/musica_opciones/usar_track.py --track music.mp3 --voice voice.wav
  --video picture.mp4 --output-dir entregas/new-version --work-dir runtime/new-mix
  --archive-track content/material/music/private-track.mp3 --source-assets-dir prior-delivery
  --video-name final.mp4 --rights-note "Ownership and authorization supplied by user"

Requires NumPy and local FFmpeg. No downloads, uploads, synthesis, loops, retiming,
EQ or timbre changes. Only resampling, constant level, a bounded voice sidechain,
brief final fade and mastering are applied. A source shorter than the video fails.
Video packets are copied unchanged. Existing inputs and nonempty outputs are preserved.
The measured ducking report is not a claim of perceptual listening or approval.
"""
from pathlib import Path
import argparse
from collections import deque
import copy
import math
import shutil
import subprocess
import numpy as np

try:
    from ._audio import duration, ffmpeg, measure, new_directory, normalize, probe, read, sha, strict_decode, video_hash, write
except ImportError:
    from _audio import duration, ffmpeg, measure, new_directory, normalize, probe, read, sha, strict_decode, video_hash, write

SR = 48000
HOP = 480
ROOT = Path(__file__).resolve().parents[2]


def resolve_track(explicit, profile, repository_root=ROOT):
    """An explicit track overrides the default; profile defaults require exact identity."""
    if explicit is not None:
        return Path(explicit), {'selection':'explicit_cli_override'}
    config=read(profile);music=config.get('music',{})
    if music.get('mode')!='user_track':
        raise ValueError('Profile music.mode is not user_track; provide --track or select a user-track profile')
    asset=music.get('asset_path');expected=music.get('source_sha256')
    if not asset or not expected:
        raise ValueError('User-track profile must include asset_path and source_sha256')
    path=Path(asset)
    if not path.is_absolute():path=Path(repository_root)/path
    if not path.is_file() or sha(path)!=expected:
        raise ValueError('Profile music source is missing or its SHA256 does not match')
    return path, {'selection':'profile_default','profile':str(Path(profile).resolve()),
                  'profile_sha256':sha(profile),'expected_track_sha256':expected}


def validate_durations(track,voice,video):
    seconds=duration(video,'video')
    if duration(track)+1/SR<seconds:
        raise ValueError('Track is shorter than the video; loops and retiming are not permitted')
    if duration(voice)>seconds+1/SR:
        raise ValueError('Voice would be truncated')
    return seconds,round(seconds*SR)


def extract_prefix(track,destination,count,log=None):
    """Decode from sample0, then trim exact resampled frames; never seek or pad."""
    ffmpeg('-v','error','-n','-i',track,'-vn','-af',f'aresample={SR},atrim=start_sample=0:end_sample={count},asetpts=PTS-STARTPTS',
           '-ac','2','-c:a','pcm_s24le',destination,log=log)
    samples=pcm(destination)
    if len(samples)!=count:
        raise ValueError('Decoded source is shorter than the video; refusing padding or loops')
    return samples


def pcm(path):
    raw=ffmpeg('-v','error','-i',path,'-vn','-ar',str(SR),'-ac','2','-f','f32le','-').stdout
    return np.frombuffer(raw,'<f4').reshape(-1,2).copy()


def save(path, values):
    if not np.isfinite(values).all() or float(np.max(np.abs(values)))>=1:
        raise ValueError(f'Clipping or invalid samples before writing {path.name}')
    result=subprocess.run(['ffmpeg','-v','error','-nostdin','-n','-f','f32le','-ar',str(SR),'-ac','2',
                           '-i','pipe:0','-c:a','pcm_s24le',str(path)],input=values.astype('<f4').tobytes(),capture_output=True)
    if result.returncode:raise RuntimeError(result.stderr.decode('utf-8','replace'))


def rms_frames(samples):
    mono_power=np.mean(samples.astype(float)**2,axis=1)
    padded=np.pad(mono_power,(0,(-len(mono_power))%HOP))
    return np.sqrt(np.mean(padded.reshape(-1,HOP),axis=1))


def gain_motion_metrics(reduction):
    changes=np.abs(np.diff(reduction))
    return {'total_variation_db':float(changes.sum()),'maximum_change_per10ms_db':float(changes.max()) if len(changes) else 0.,
            'p95_change_per10ms_db':float(np.percentile(changes,95)) if len(changes) else 0.,
            'changes_over025db_per10ms':int((changes>.25).sum()),
            'changes_over1db_per50ms':int((np.abs(reduction[5:]-reduction[:-5])>1).sum())}


def load_voice_regions(path, seconds):
    """Read final timeline coordinates, never source_start/source_end from an EDL."""
    document=read(path)
    blocks=document.get('blocks') if isinstance(document,dict) else document
    if not isinstance(blocks,list) or not blocks:raise ValueError('Voice regions must contain a nonempty blocks list')
    regions=[]
    for index,block in enumerate(blocks):
        if not isinstance(block,dict):raise ValueError('Each voice region must be an object with start/end')
        try:start=float(block['start']);end=float(block['end'])
        except (KeyError,TypeError,ValueError):raise ValueError('Each voice region needs numeric start/end') from None
        if not all(math.isfinite(value) for value in (start,end)) or not 0<=start<end<=seconds+1/SR or round(end*SR)<=round(start*SR):
            raise ValueError('Voice region lies outside the final timeline')
        if regions and start<regions[-1]['end']:raise ValueError('Voice regions must be ordered and nonoverlapping')
        regions.append({'id':str(block.get('id',f'b{index+1:02d}')),'start':start,'end':min(end,seconds)})
    return regions


def window_levels(samples):
    """RMS and rectangular-window DFT energy; analysis only, no rendered audio EQ."""
    values=np.asarray(samples,dtype=float)
    full=float(np.sqrt(np.mean(values**2)))
    spectrum=np.fft.rfft(values,axis=0)
    frequencies=np.fft.rfftfreq(len(values),1/SR)
    band=(frequencies>=300)&(frequencies<=3400)
    # All selected bins have conjugate negative-frequency partners.
    band_rms=float(np.sqrt(2*np.sum(np.abs(spectrum[band])**2)/(len(values)**2*values.shape[1])))
    return {'fullband_dbfs':20*math.log10(max(full,1e-12)),
            'speechband_dbfs':20*math.log10(max(band_rms,1e-12))}


def voice_music_separation(voice,music,regions,gate_dbfs=-32.,target_db=10.,band_gate_dbfs=-42.,activity_voice=None):
    """Measure both real stems in 200ms windows, 100ms hop, within each phrase."""
    if len(voice)!=len(music):raise ValueError('Stem durations differ')
    detector=voice if activity_voice is None else activity_voice
    if len(detector)!=len(voice):raise ValueError('Activity reference duration differs')
    blocks=[]
    for region in regions:
        first=round(region['start']*SR);last=min(len(voice),round(region['end']*SR))
        width=min(round(.2*SR),last-first)
        starts=list(range(first,last-width+1,round(.1*SR)))
        if starts[-1]!=last-width:starts.append(last-width)
        windows=[];excluded=[]
        for start in starts:
            activity_level=window_levels(detector[start:start+width])
            voice_level=window_levels(voice[start:start+width])
            if activity_level['fullband_dbfs']<gate_dbfs:
                excluded.append({'start':start/SR,'end':(start+width)/SR,'activity_voice':activity_level});continue
            music_level=window_levels(music[start:start+width])
            windows.append({'start':start/SR,'end':(start+width)/SR,
                            'voice':voice_level,'music':music_level,
                            'activity_voice':activity_level,'speechband_active':activity_level['speechband_dbfs']>=band_gate_dbfs,
                            'fullband_lead_db':voice_level['fullband_dbfs']-music_level['fullband_dbfs'],
                            'speechband_lead_db':voice_level['speechband_dbfs']-music_level['speechband_dbfs']})
        metrics={}
        for field in ('fullband_lead_db','speechband_lead_db'):
            values=[window[field] for window in windows if field=='fullband_lead_db' or window['speechband_active']]
            metrics[field]={'minimum':min(values),'p10':float(np.percentile(values,10)),
                            'median':float(np.median(values)),'below_target':sum(value<target_db for value in values)} if values else None
        blocks.append({**region,'active_windows':len(windows),'excluded_quiet_windows':len(excluded),
                       'excluded_quiet_window_details':excluded,
                       'excluded_speechband_windows':sum(not window['speechband_active'] for window in windows),
                       'statistics':metrics,'windows':windows})
    return {'method':'Independent stereo RMS and rectangular-window DFT energy in300–3400Hz; no EQ applied to rendered stems.',
            'window_ms':200,'hop_ms':100,'tail_window_anchored_to_region_end':True,
            'voice_gate_fullband_dbfs':gate_dbfs,'voice_gate_speechband_dbfs':band_gate_dbfs,'target_lead_db':target_db,
            'activity_reference':'Supplied normalized clean voice' if activity_voice is not None else 'Voice stem under measurement',
            'blocks':blocks,'perceptual_listening':False}


def phrase_floor(voice,music,regions,minimum_db=12.,target_lead_db=14.,anticipation_ms=120.,recovery_ms=300.,maximum_db=18.):
    """Bound a held phrase floor by active-window p10/median, not breath-tail minima."""
    calibration=voice_music_separation(voice,music,regions,target_db=target_lead_db)
    reduction=np.zeros(len(voice))
    calibrated=[]
    for block in calibration['blocks']:
        if not block['active_windows']:raise ValueError(f"No measurable voice in region {block['id']}")
        measured=[value for value in block['statistics'].values() if value is not None]
        weakest=min(value['minimum'] for value in measured)
        required=max(minimum_db,*(10-value['p10'] for value in measured),*(target_lead_db-value['median'] for value in measured))
        depth=min(maximum_db,required)
        start=block['start'];end=block['end']
        first=max(0,math.floor((start-anticipation_ms/1000)*SR))
        last=min(len(voice),math.ceil((end+recovery_ms/1000)*SR)+1)
        times=np.arange(first,last)/SR
        attack=np.clip((times-start+anticipation_ms/1000)/(anticipation_ms/1000),0,1)
        release=np.clip((times-end)/(recovery_ms/1000),0,1)
        curve=depth*(.5-.5*np.cos(np.pi*attack))*(.5+.5*np.cos(np.pi*release))
        reduction[first:last]=np.maximum(reduction[first:last],curve)
        calibrated.append({'id':block['id'],'start':start,'end':end,'floor_db':depth,
                           'requested_floor_db':required,'limited_by_maximum':required>maximum_db,
                           'weakest_preduck_lead_db':weakest,'calibration_active_windows':block['active_windows']})
    return reduction,{'minimum_floor_db':minimum_db,'maximum_floor_db':maximum_db,'target_median_lead_db':target_lead_db,'target_p10_lead_db':10.,
                      'anticipation_ms':anticipation_ms,'recovery_ms':recovery_ms,
                      'shape':'Half-cosine dB ramps; fixed floor throughout each final-timeline phrase; overlapping ramps use maximum, not sum.',
                      'blocks':calibrated,'calibration':calibration}


def sidechain(voice, preduck, threshold_db, ratio, knee_db, maximum_db, attack_ms, release_ms, hold_ms=0,
              voice_regions=None,region_minimum_db=12.,region_target_lead_db=14.,region_maximum_db=18.):
    detector=rms_frames(voice)
    level_db=20*np.log10(np.maximum(detector,1e-12))
    over=level_db-threshold_db
    strength=1-1/ratio
    # Quadratic soft knee joined continuously to the ordinary compressor curve.
    target=np.where(over<=-knee_db/2,0,np.where(over>=knee_db/2,strength*over,
                    strength*(over+knee_db/2)**2/(2*knee_db)))
    target=np.clip(target,0,maximum_db)
    raw_target=target.copy()
    # A causal peak hold avoids bringing music up between syllables. It changes
    # only the detector envelope, never source sample order or playback timing.
    hold_frames=round(hold_ms/1000*SR/HOP)
    if hold_frames:
        candidates=deque()
        for index,value in enumerate(raw_target):
            while candidates and candidates[0]<index-hold_frames:candidates.popleft()
            while candidates and raw_target[candidates[-1]]<=value:candidates.pop()
            candidates.append(index)
            target[index]=raw_target[candidates[0]]
    attack=math.exp(-(HOP/SR)/(attack_ms/1000))
    release=math.exp(-(HOP/SR)/(release_ms/1000))
    reduction=np.zeros(len(target))
    state=0.
    for index,desired in enumerate(target):
        coefficient=attack if desired>state else release
        state=coefficient*state+(1-coefficient)*desired
        reduction[index]=state
    positions=np.arange(len(reduction))*HOP
    sample_reduction=np.interp(np.arange(len(voice)),positions,reduction)
    region_metrics=None
    if voice_regions is not None:
        floor,region_metrics=phrase_floor(voice,preduck,voice_regions,region_minimum_db,region_target_lead_db,maximum_db=region_maximum_db)
        sample_reduction=np.maximum(sample_reduction,floor)
        reduction=sample_reduction[positions]
    ducked=preduck*10**(-sample_reduction[:,None]/20)
    before_rms=rms_frames(preduck);after_rms=rms_frames(ducked)
    measurable=before_rms>1e-7
    measured=20*np.log10(np.maximum(before_rms,1e-12)/np.maximum(after_rms,1e-12))
    speech=(level_db>=-35)&measurable
    quiet=(level_db<-35)&measurable
    pauses=[]
    start=None
    for index,in_pause in enumerate(np.r_[quiet,False]):
        if in_pause and start is None:start=index
        elif not in_pause and start is not None:
            if (index-start)*HOP/SR>=.15:
                pauses.append({'start_seconds':start*HOP/SR,'end_seconds':index*HOP/SR,
                               'reduction_start_db':float(reduction[start]),'reduction_end_db':float(reduction[index-1]),
                               'recovered_db':float(reduction[start]-reduction[index-1])})
            start=None
    summary={'detector':'Stereo voice RMS in10ms blocks; quadratic soft knee; smoothed reduction in dB interpolated at48kHz.',
             'threshold_dbfs':threshold_db,'ratio':ratio,'knee_db':knee_db,'maximum_reduction_db':maximum_db,
             'attack_ms':attack_ms,'release_ms':release_ms,'hold_ms':hold_ms,'speech_measurement_gate_dbfs':-35,
             'measurement':'Actual pre/post music RMS ratio per10ms; before final fade and master.',
             'speech_reduction_percentiles_db':dict(zip(['p10','p50','p90'],np.percentile(measured[speech],[10,50,90]).tolist())) if speech.any() else None,
             'quiet_reduction_median_db':float(np.median(measured[quiet])) if quiet.any() else None,
             'measured_maximum_db':float(np.max(measured[measurable])) if measurable.any() else None,
             'speech_seconds':float(speech.sum()*HOP/SR),'quiet_seconds':float(quiet.sum()*HOP/SR),
             'pauses_at_least150ms':pauses,'gain_motion':gain_motion_metrics(reduction),'perceptual_listening':False}
    envelope={'hop_samples':HOP,'sample_rate':SR,'seconds':(positions/SR).tolist(),
              'voice_rms_dbfs':level_db.tolist(),'raw_target_reduction_db':raw_target.tolist(),'target_reduction_db':target.tolist(),
              'smoothed_reduction_db':reduction.tolist(),'measured_music_reduction_db':measured.tolist()}
    if region_metrics is not None:
        summary['voice_regions']=region_metrics
        summary['maximum_reduction_db']=max(maximum_db,max(block['floor_db'] for block in region_metrics['blocks']))
        summary['sidechain_curve_maximum_db']=maximum_db
        summary['separation_before_fade_master']=voice_music_separation(voice,ducked,voice_regions)
    return ducked,summary,envelope


def fixed_master(source,destination,log_dir,target=-14,peak=-2.8):
    """Constant loudness-derived gain, then oversampled peak limiting without auto-level."""
    before=measure(source,log=log_dir/'fixed-master-before.log')
    gain_db=target-float(before['input_i'])
    ceiling=10**(peak/20)
    graph=(f'volume={gain_db}dB,aresample=192000,'
           f'alimiter=limit={ceiling}:attack=5:release=80:level=false:asc=false:latency=true,aresample={SR}')
    ffmpeg('-v','error','-n','-i',source,'-af',graph,'-ar',str(SR),'-ac','2','-c:a','pcm_s24le',destination,
           log=log_dir/'fixed-master-render.log')
    after=measure(destination,log=log_dir/'fixed-master-after.log')
    if abs(duration(source)-duration(destination))>1/SR:
        raise RuntimeError('Master limiter changed duration despite latency compensation')
    return after,{'mode':'fixed_gain_peak_limiter','constant_gain_db':gain_db,
                  'peak_limit_dbtp':peak,'oversample_rate':192000,'limiter_attack_ms':5,'limiter_release_ms':80,
                  'automatic_level':False,'automatic_release':False,'latency_compensation':True,
                  'raw_metrics':before,'target_lufs':target}


def voice_only_master(voice_source,music,destination,work_dir,log_dir,mix_gain_db=2.05,voice_peak_db=-5.2,peak=-2.8):
    """Limit voice before summing. The final music path contains only constant gain."""
    limited_voice=work_dir/'voz_limitada_antes_suma.wav'
    graph=(f'volume={mix_gain_db}dB,aresample=192000,'
           f'alimiter=limit={10**(voice_peak_db/20)}:attack=5:release=80:level=false:asc=false:latency=true,aresample={SR}')
    ffmpeg('-v','error','-n','-i',voice_source,'-af',graph,'-ar',str(SR),'-ac','2',
           '-c:a','pcm_s24le',limited_voice,log=log_dir/'voice-only-limiter.log')
    voice=pcm(limited_voice).astype(float)
    if len(voice)!=len(music):raise RuntimeError('Voice-only limiter changed source duration')
    music_scaled=np.asarray(music,dtype=float)*10**(mix_gain_db/20)
    summed=voice+music_scaled
    # Uniform sample headroom permits PCM measurement without touching dynamics.
    preliminary_gain=min(1.,.95/max(float(np.max(np.abs(summed))),1e-15))
    before=work_dir/'suma_lineal_pre_ganancia_final.wav'
    save(before,summed*preliminary_gain)
    measured=measure(before,log=log_dir/'linear-sum-before.log')
    extra_gain_db=min(0.,peak-float(measured['input_tp']))
    total_gain=preliminary_gain*10**(extra_gain_db/20)
    # No limiter, compressor, loudnorm or EQ on this sum. Both stems share a
    # single scalar for final headroom, never a time-varying bus envelope.
    save(work_dir/'voz_final.wav',voice*total_gain)
    save(work_dir/'musica_final.wav',music_scaled*total_gain)
    save(destination,summed*total_gain)
    after=measure(destination,log=log_dir/'voice-only-master-after.log')
    return after,{'mode':'voice_only_peak_control_linear_sum','mix_gain_db':mix_gain_db,
                  'voice_peak_limit_dbfs':voice_peak_db,'voice_limiter_attack_ms':5,'voice_limiter_release_ms':80,
                  'voice_limiter_auto_level':False,'voice_limiter_latency_compensation':True,
                  'bus_dynamic_processing':False,'final_constant_gain_db':20*math.log10(total_gain),
                  'constant_gain_after_saved_sum_db':extra_gain_db,
                  'music_gain_after_sidechain_db':mix_gain_db+20*math.log10(total_gain),
                  'peak_ceiling_dbtp':peak,'target_lufs':-14,'accepted_encoded_lufs_range':[-18,-13],
                  'level_priority':'Continuous music and peak headroom take priority over forcing exactly-14LUFS.',
                  'linear_sum_metrics':measured,
                  'stems':{name:str((work_dir/name).resolve()) for name in ('voz_limitada_antes_suma.wav','voz_final.wav','musica_final.wav','suma_lineal_pre_ganancia_final.wav')}}


def update_plan(source_plan,result,master,video,music_manifest):
    """Keep the proven visual plan and replace every current audio attribution."""
    plan=copy.deepcopy(read(source_plan))
    # A new review is not a publication receipt. Do not inherit stale destination IDs,
    # published flags or claims that belonged to the source delivery.
    for key in list(plan):
        if key.lower().startswith(('publication','published','instagram')):plan.pop(key)
    previous={'source_plan_sha256':sha(source_plan),'source_plan':str(Path(source_plan).resolve()),
              'scope':'Historical audio only; superseded by current plan.music and plan.audio.',
              'audio':plan.get('audio'),'audio_stage':plan.get('audio_stage'),'revision':plan.get('revision')}
    for key in ('music','music_direction','music_selection','stems'):
        if key in plan:previous[key]=plan.pop(key)
    plan['audio_history']=[*plan.get('audio_history',[]),previous]
    plan.update({'audio':str(master.resolve()),'audio_stage':'Authorized supplied track from0 at1x; gentle voice sidechain; mastered once; AAC192k mux.',
                 'music':{'mode':'user_track','source':result['source_track'],'source_sha256':result['track_sha256'],
                          'source_start_seconds':0,'playback_rate':1,'loop':False,'trim_to_video_duration':True,
                          'out_seconds':result['music_edit']['out_seconds'],'rights_basis':result['rights_basis'],
                          'ducking':result['ducking']},
                 'profile_scope':'Inherited profile describes preserved visuals/timing. Any former music direction is historical; current audio is plan.music.',
                 'current_editorial_profile':result['track_selection'],
                 'master_sha256':sha(master),'final_file':str(video.resolve()),'final_sha256':sha(video),'final_bytes':video.stat().st_size,
                 'encoded_info':probe(video),'audio_revision':{'source_plan_sha256':sha(source_plan),
                 'music_manifest':str(music_manifest.resolve()),'image_packets_preserved':True},
                 'revision':f'Audio revision: {video.stem}; authorized source track from0; image packets unchanged.',
                 'plan_state':'final_export_with_authorized_track','publication_performed':False,'perceptual_listening':False})
    return plan


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ('voice','video','output-dir','work-dir'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--track',type=Path,help='Explicit source override. Omit to load the verified user_track default from --profile.')
    parser.add_argument('--profile',type=Path,default=ROOT/'config/video-style.json')
    parser.add_argument('--archive-track',type=Path)
    parser.add_argument('--source-assets-dir',type=Path)
    parser.add_argument('--voice-regions',type=Path,help='Final voice EDL with blocks [{start,end}]; holds a calibrated music floor throughout each phrase.')
    parser.add_argument('--region-minimum-db',type=float,default=12,help='Minimum phrase attenuation when --voice-regions is supplied; raised if measured separation needs it.')
    parser.add_argument('--region-maximum-db',type=float,default=18,help='Maximum held phrase attenuation; reports any unmet statistical target without muting music further.')
    parser.add_argument('--region-target-lead-db',type=float,default=14,help='Median voice lead target in200ms active windows; p10 target10dB, activity gates-32dBFS fullband/-42dBFS speechband.')
    parser.add_argument('--voice-lufs',type=float,help='Optional constant clean-voice gain toward this LUFS target, capped at -3dBTP; never changes timing or compresses.')
    parser.add_argument('--video-name',default='video.mp4')
    parser.add_argument('--rights-note',required=True)
    parser.add_argument('--music-lufs',type=float,default=-23.5,help='Constant gain target before ducking; no music compressor/EQ.')
    parser.add_argument('--threshold-db',type=float,default=-28)
    parser.add_argument('--ratio',type=float,default=2)
    parser.add_argument('--knee-db',type=float,default=8)
    parser.add_argument('--max-reduction-db',type=float,default=6)
    parser.add_argument('--attack-ms',type=float,default=20)
    parser.add_argument('--release-ms',type=float,default=280)
    parser.add_argument('--hold-ms',type=float,default=0,help='Causal detector hold0–250ms; stabilizes music between syllables without delaying audio.')
    parser.add_argument('--mastering',choices=['loudnorm','fixed-limiter','voice-only'],default='loudnorm',help='Historical bus modes or voice-only peak control followed by a strictly linear music sum.')
    parser.add_argument('--mix-gain-db',type=float,default=2.05,help='Fixed voice/music gain for voice-only mode; no adaptive bus normalization.')
    parser.add_argument('--voice-peak-db',type=float,default=-5.2,help='Voice-only limiter ceiling before adding music.')
    parser.add_argument('--fade-out',type=float,default=.4)
    args=parser.parse_args(argv)
    values=[args.music_lufs,args.threshold_db,args.ratio,args.knee_db,args.max_reduction_db,args.attack_ms,args.release_ms,args.hold_ms,args.mix_gain_db,args.voice_peak_db,args.fade_out,args.region_minimum_db,args.region_maximum_db,args.region_target_lead_db]
    if args.voice_lufs is not None:values.append(args.voice_lufs)
    if not all(math.isfinite(value) for value in values):parser.error('Numerical parameters must be finite')
    if not -40<=args.music_lufs<=-12 or not -50<=args.threshold_db<=-8:parser.error('Invalid music or detector level')
    if not 1<args.ratio<=10 or not 1<=args.knee_db<=20 or not 0<args.max_reduction_db<=12:parser.error('Invalid compressor curve')
    if not 15<=args.attack_ms<=25 or not 220<=args.release_ms<=320:parser.error('Use gentle attack15–25ms and release220–320ms')
    if not 0<=args.hold_ms<=250:parser.error('Detector hold must be between0 and250ms')
    if not -12<=args.mix_gain_db<=12 or not -12<=args.voice_peak_db<=-3:parser.error('Invalid voice-only gain or limiter ceiling')
    if not 0<=args.fade_out<=1:parser.error('Fadeout must be between0 and1second')
    if not 0<=args.region_minimum_db<=args.region_maximum_db<=24 or not 10<=args.region_target_lead_db<=24:parser.error('Invalid phrase attenuation or voice lead target')
    if args.voice_lufs is not None and not -30<=args.voice_lufs<=-12:parser.error('Voice loudness target must be between-30 and-12LUFS')
    if args.voice_regions and args.mastering!='voice-only':parser.error('--voice-regions requires --mastering voice-only for final stem verification')
    if Path(args.video_name).name!=args.video_name or Path(args.video_name).suffix.lower()!='.mp4':parser.error('--video-name must be an MP4 basename')
    try:
        args.track,selection=resolve_track(args.track,args.profile)
        seconds,count=validate_durations(args.track,args.voice,args.video)
        regions=load_voice_regions(args.voice_regions,seconds) if args.voice_regions else None
    except (ValueError,FileNotFoundError) as error:parser.error(str(error))
    if args.fade_out>=seconds:parser.error('Fadeout must be shorter than the video')
    if args.output_dir.resolve()==args.work_dir.resolve():parser.error('Delivery and work directories must differ')
    for path in (args.output_dir,args.work_dir):
        if path.exists() and (not path.is_dir() or any(path.iterdir())):parser.error(f'Output must be new or empty: {path}')
    hashes={'track':sha(args.track),'voice':sha(args.voice),'video':sha(args.video)}
    region_hash=sha(args.voice_regions) if args.voice_regions else None
    source_video_packets=video_hash(args.video)
    stored_track=args.track
    if args.archive_track:
        if args.archive_track.exists() and sha(args.archive_track)!=hashes['track']:parser.error('Archive destination contains a different track')
        args.archive_track.parent.mkdir(parents=True,exist_ok=True)
        if not args.archive_track.exists():shutil.copy2(args.track,args.archive_track)
        if sha(args.archive_track)!=hashes['track']:raise RuntimeError('Archive hash mismatch')
        stored_track=args.archive_track
    work=new_directory(args.work_dir);out=new_directory(args.output_dir)
    music_dir=out/'musica';music_dir.mkdir();logs=work/'logs';logs.mkdir()
    excerpt=work/'track_desde_cero.wav'
    # Decoder removes MP3 encoder padding; there is deliberately no input seek.
    track=extract_prefix(stored_track,excerpt,count,log=logs/'decode-track-from-zero.log')
    voice=pcm(args.voice)
    if len(voice)>count:raise RuntimeError('Decoded voice would be truncated')
    voice=np.pad(voice,((0,count-len(voice)),(0,0)))
    voice_level={'mode':'unchanged','constant_gain_db':0.}
    if args.voice_lufs is not None:
        # Measure the actual aligned stereo stem: duplicating a mono source into
        # two channels changes integrated LUFS even though per-channel RMS does not.
        aligned_unscaled=work/'voz_alineada_sin_ganancia.wav';save(aligned_unscaled,voice)
        voice_metrics=measure(aligned_unscaled,log=logs/'clean-voice-before-level.log')
        requested_gain=args.voice_lufs-float(voice_metrics['input_i'])
        voice_gain=min(requested_gain,-3-float(voice_metrics['input_tp']),
                       20*math.log10(.95/max(float(np.max(np.abs(voice))),1e-12)))
        if not math.isfinite(voice_gain):raise RuntimeError('Cannot normalize unmeasurable clean voice')
        voice=voice*10**(voice_gain/20)
        voice_level={'mode':'constant_gain_with_true_peak_headroom','constant_gain_db':voice_gain,
                     'target_lufs':args.voice_lufs,'predicted_lufs':float(voice_metrics['input_i'])+voice_gain,
                     'true_peak_ceiling_db':-3,'limited_by_headroom':voice_gain<requested_gain-1e-6,
                     'measurement_source':str(aligned_unscaled.resolve()),'input_metrics':voice_metrics}
    save(work/'voz_alineada.wav',voice)
    excerpt_metrics=measure(excerpt)
    gain_db=args.music_lufs-float(excerpt_metrics['input_i'])
    preduck=track*10**(gain_db/20)
    save(work/'musica_preduck.wav',preduck)
    ducked,duck_metrics,envelope=sidechain(voice,preduck,args.threshold_db,args.ratio,args.knee_db,
                                         args.max_reduction_db,args.attack_ms,args.release_ms,args.hold_ms,
                                         regions,args.region_minimum_db,args.region_target_lead_db,args.region_maximum_db)
    save(work/'musica_postduck_sin_fade.wav',ducked)
    write(work/'envolvente-ducking.json',envelope);write(work/'mediciones-ducking.json',duck_metrics)
    fade=np.ones(count)
    if args.fade_out:
        length=round(args.fade_out*SR);fade[-length:]=np.linspace(1,0,length)
    music=ducked*fade[:,None]
    save(work/'musica_postduck.wav',music)
    mix=voice+music
    # A uniform preparatory gain only prevents PCM overflow; no input is edited.
    pre_master_gain=min(1.,.95/max(float(np.max(np.abs(mix))),1e-12))
    raw=work/'mezcla_sin_master.wav';save(raw,mix*pre_master_gain)
    master=music_dir/'master.wav'
    if args.mastering=='voice-only':
        master_metrics,mastering_method=voice_only_master(work/'voz_alineada.wav',music,master,work,logs,args.mix_gain_db,args.voice_peak_db)
    elif args.mastering=='fixed-limiter':
        master_metrics,mastering_method=fixed_master(raw,master,logs)
    else:
        master_metrics=normalize(raw,master,-14,-2.7,logs)
        mastering_method={'mode':'two_pass_loudnorm','target_lufs':-14,'peak_ceiling_dbtp':-2.7,
                          'note':'linear requested; FFmpeg may use dynamic normalization when peak/headroom requires it.'}
    final_separation=None
    if regions is not None:
        final_separation=voice_music_separation(pcm(work/'voz_final.wav'),pcm(work/'musica_final.wav'),regions,activity_voice=voice)
        final_separation['targets']={'p10_minimum_db':10.,'median_minimum_db':args.region_target_lead_db,
                                     'isolated_window_minimum_is_not_acceptance_threshold':True}
        final_separation['checks_passed']=all(block['active_windows']>0 and
            all(value is not None and value['p10']>=10 and value['median']>=args.region_target_lead_db
                for value in block['statistics'].values()) for block in final_separation['blocks'])
        write(work/'separacion-voz-musica-final.json',final_separation)
    master_mp3=music_dir/'master.mp3'
    ffmpeg('-v','error','-n','-i',master,'-c:a','libmp3lame','-b:a','256k',master_mp3)
    video=out/args.video_name
    ffmpeg('-v','error','-n','-i',args.video,'-i',master,'-map','0:v:0','-map','1:a:0',
           '-c:v','copy','-c:a','aac','-b:a','192k','-t',seconds,'-movflags','+faststart',video,log=logs/'mux-video.log')
    encoded_metrics=measure(video,log=logs/'encoded-video-loudness.log')
    lower_lufs,upper_lufs=(-18,-13) if args.mastering=='voice-only' else (-14.8,-13.2)
    if not lower_lufs<=float(encoded_metrics['input_i'])<=upper_lufs or float(encoded_metrics['input_tp'])>=-2:
        raise RuntimeError('Encoded reel misses loudness/peak target')
    if video_hash(video)!=source_video_packets:raise RuntimeError('Copied video packet identity differs')
    for path in (master,master_mp3,video):strict_decode(path,logs/(path.stem+'-strict-decode.log'))
    copied={}
    if args.source_assets_dir:
        for name in ('portada.jpg','copy.txt','subtitulos.srt','subtitulos-renderizados.ass'):
            source=args.source_assets_dir/name
            if not source.is_file():raise FileNotFoundError(source)
            shutil.copy2(source,out/name)
            copied[name]={'source_sha256':sha(source),'output_sha256':sha(out/name)}
    result={'schema_version':1,'source_track':str(stored_track.resolve()),'original_track':str(args.track.resolve()),'track_selection':selection,
            'track_sha256':hashes['track'],'rights_basis':args.rights_note,'source_track_seconds':duration(stored_track),
            'source_voice':str(args.voice.resolve()),'voice_sha256':hashes['voice'],
            'source_video':str(args.video.resolve()),'source_video_sha256':hashes['video'],
            'music_edit':{'in_seconds':0,'out_seconds':count/SR,'decoded_start_sample':0,'decoded_sample_rate':SR,
                          'speed':1,'loops':0,'internal_cuts':0,'equalization':False,'fade_out_seconds':args.fade_out,
                          'constant_gain_db':gain_db,'preduck_lufs_target':args.music_lufs},
            'ducking':duck_metrics,'pre_master_uniform_gain':pre_master_gain,
            'voice_edit':{'speed':1,'cuts':0,'pitch_change':False,'padding_only_at_end_samples':count-round(duration(args.voice)*SR),
                          'peak_control_before_music_sum':args.mastering=='voice-only','level':voice_level},
            'master_metrics':master_metrics,'mastering_method':mastering_method,'encoded_metrics':encoded_metrics,
            'editing_order':{'supplied_picture_and_voice_treated_as_final':True,'clean_voice_review':'operator_required',
                             'music_added_over_supplied_timeline':True,
                             'reused_previous_mixed_audio':False,'track_edl_applied':False},
            'video_packet_hash':source_video_packets,'video_packets_identical':True,
            'master':str(master.resolve()),'master_sha256':sha(master),'video':str(video.resolve()),'video_sha256':sha(video),
            'copied_assets':copied,'script_sha256':sha(Path(__file__)),'perceptual_listening':False,
            'publication_performed':False,'checks':{'full_decode':True,'no_source_edits':False},
            'work_files':{name:str((work/name).resolve()) for name in ('track_desde_cero.wav','voz_alineada.wav','musica_preduck.wav','musica_postduck_sin_fade.wav','musica_postduck.wav','envolvente-ducking.json','mediciones-ducking.json')},
            'limitations':['Gain measurements do not certify audible comfort or absence of perceived pumping.','Mastering and AAC encoding change samples, but no narration timing/content or image packets are edited.']}
    if args.mastering=='voice-only':result['work_files'].update(mastering_method['stems'])
    if regions is not None:
        result['voice_regions']={'source':str(args.voice_regions.resolve()),'sha256':region_hash,
                                 'coordinates':'Final timeline start/end; source coordinates are never used for music edits.'}
        result['final_voice_music_separation']=final_separation
        result['work_files']['separacion-voz-musica-final.json']=str((work/'separacion-voz-musica-final.json').resolve())
        if sha(args.voice_regions)!=region_hash:raise RuntimeError('Voice regions changed during rendering')
    result['checks']['no_source_edits']=hashes=={'track':sha(args.track),'voice':sha(args.voice),'video':sha(args.video)}
    if not result['checks']['no_source_edits']:raise RuntimeError('An input changed during rendering')
    write(work/'procedencia-y-mezcla.json',result);write(music_dir/'procedencia-y-mezcla.json',result)
    if args.source_assets_dir and (args.source_assets_dir/'plan-y-procedencia.json').is_file():
        source_plan=args.source_assets_dir/'plan-y-procedencia.json'
        plan=update_plan(source_plan,result,master,video,music_dir/'procedencia-y-mezcla.json')
        write(out/'plan-y-procedencia.json',plan)
    print('COMPLETE',flush=True)
    print({'master':str(master),'video':str(video),'constant_music_gain_db':gain_db,
           'speech_reduction_db':duck_metrics['speech_reduction_percentiles_db'],
           'encoded_lufs':encoded_metrics['input_i'],'encoded_peak_dbtp':encoded_metrics['input_tp'],
           'video_packets_identical':True},flush=True)


if __name__=='__main__':main()
