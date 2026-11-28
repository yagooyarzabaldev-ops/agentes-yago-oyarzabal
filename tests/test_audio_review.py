"""Local fixtures for the production audio audit; no videos or remote services."""
from pathlib import Path
import importlib
import json
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

try:
    import numpy as np
except ImportError:
    np=None


@unittest.skipIf(np is None,'NumPy is needed for the audio audit')
class AudioReviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module=importlib.import_module('scripts.musica_opciones.revisar_mezcla')

    def signal(self,seconds=4):
        rate=self.module.SR;t=np.arange(round(seconds*rate))/rate
        rng=np.random.default_rng(2847)
        noise=np.convolve(rng.normal(0,.03,len(t)),np.ones(11)/11,mode='same')
        left=.08*np.sin(2*np.pi*713.4*t)+.04*np.sin(2*np.pi*1283.2*t)+noise
        right=.07*np.sin(2*np.pi*817.3*t)+.035*np.sin(2*np.pi*1437.1*t)+noise*.8
        return np.column_stack((left,right))

    def test_half_narration_cannot_pass_by_padding_or_oversized_edl(self):
        m=self.module;voice=self.signal();voice[2*m.SR:]=0
        normal=m.narration_presence(voice,[{'id':'first','start':0,'end':2}],4,{},m.DEFAULT_POLICY)
        self.assertFalse(normal['coverage_passed']);self.assertFalse(normal['tail_passed'])
        inflated=m.narration_presence(voice,[{'id':'fake_full','start':0,'end':4}],4,{},m.DEFAULT_POLICY)
        self.assertTrue(inflated['coverage_passed'])
        self.assertFalse(inflated['tail_passed'],'Nominal EDL coverage cannot turn trailing silence into narration')
        self.assertEqual(inflated['last_detected_voice_end'],2)

    def test_final_pause_needs_explicit_reason_and_no_overlap_with_voice(self):
        m=self.module;voice=self.signal();voice[3*m.SR:]=0
        regions=[{'id':'voice','start':0,'end':3}]
        document={'intentional_pauses':[{'start':3,'end':4,'reason':'Let the final result breathe'}]}
        report=m.narration_presence(voice,regions,4,document,m.DEFAULT_POLICY)
        self.assertTrue(report['coverage_passed']);self.assertTrue(report['tail_passed'])
        document['intentional_pauses'][0]['reason']=''
        self.assertFalse(m.narration_presence(voice,regions,4,document,m.DEFAULT_POLICY)['tail_passed'])
        document['intentional_pauses'][0]['reason']='Closing';document['intentional_pauses'][0]['start']=2
        self.assertFalse(m.narration_presence(voice,regions,4,document,m.DEFAULT_POLICY)['tail_passed'])

    def test_music_origin_allows_ducking_but_detects_seek_loop_and_mute(self):
        m=self.module;source=self.signal();t=np.arange(len(source))/m.SR
        gain=.12+.06*np.cos(2*np.pi*t/.8)
        good=source*gain[:,None]
        self.assertTrue(m.compare_music_origin(source,good,0,m.DEFAULT_POLICY)['passed'])
        shifted=np.roll(source,round(.13*m.SR),axis=0)*.1
        self.assertFalse(m.compare_music_origin(source,shifted,0,m.DEFAULT_POLICY)['passed'])
        looped=good.copy();looped[2*m.SR:]=good[:2*m.SR]
        self.assertFalse(m.compare_music_origin(source,looped,0,m.DEFAULT_POLICY)['passed'])
        muted=good.copy();muted[m.SR:2*m.SR]=0
        self.assertFalse(m.compare_music_origin(source,muted,0,m.DEFAULT_POLICY)['passed'])

    def test_aac_comparison_does_not_hide_gain_delay_or_a_missing_section(self):
        m=self.module;expected=self.signal()
        self.assertTrue(m.compare_encoded_mix(expected,expected,m.DEFAULT_POLICY)['passed'])
        for changed in (expected*.7,np.roll(expected,480,axis=0),np.r_[expected[:m.SR],np.zeros_like(expected[m.SR:2*m.SR]),expected[2*m.SR:]]):
            self.assertFalse(m.compare_encoded_mix(expected,changed,m.DEFAULT_POLICY)['passed'])
        # Legal inaudible encoder padding is distinct from truncation or added audio.
        self.assertTrue(m.compare_encoded_mix(expected,np.pad(expected,((0,512),(0,0))),m.DEFAULT_POLICY)['passed'])
        self.assertFalse(m.compare_encoded_mix(expected,expected[:-1],m.DEFAULT_POLICY)['passed'])
        self.assertFalse(m.compare_encoded_mix(expected,np.r_[expected,np.ones((512,2))*.1],m.DEFAULT_POLICY)['passed'])

    def fixture(self,root,music_only=False,loud_music=False,omit_music_in_export=False):
        m=self.module;source=self.signal();t=np.arange(len(source))/m.SR
        regions=[{'id':'a','start':.2,'end':1.8},{'id':'b','start':2.6,'end':3.9}]
        spoken=.13*np.sin(2*np.pi*413.7*t)+.065*np.sin(2*np.pi*1179.3*t)
        spoken*=((t>=.2)&(t<1.8))|((t>=2.6)&(t<3.9))
        voice=np.column_stack((spoken,spoken))
        music=source*(1.8 if loud_music else .1)
        music[-4800:]*=np.linspace(1,0,4800)[:,None]
        if music_only:voice=np.zeros_like(music)
        def wav(name,values):
            path=root/name
            with wave.open(str(path),'wb') as stream:
                stream.setnchannels(2);stream.setsampwidth(2);stream.setframerate(m.SR)
                stream.writeframes(np.round(np.clip(values,-.99,.99)*32767).astype('<i2').tobytes())
            return path
        source_path=wav('source.wav',source);music_path=wav('music.wav',music)
        voice_path=None if music_only else wav('voice.wav',voice)
        # Encode the quantized final stems, not the unquantized generators.
        final_music=m.mixer.pcm(music_path)
        final_voice=np.zeros_like(music) if music_only else m.mixer.pcm(voice_path)
        sum_path=wav('sum.wav',final_voice+(0 if omit_music_in_export else final_music))
        export=root/'export.m4a'
        subprocess.run(['ffmpeg','-v','error','-nostdin','-i',str(sum_path),'-c:a','aac','-b:a','192k',str(export)],check=True,capture_output=True)
        edl=None
        if not music_only:
            edl=root/'voice-edl.json';edl.write_text(json.dumps({'blocks':regions}),encoding='utf-8')
        manifest={'track_sha256':m.sha(source_path),'music_edit':{'in_seconds':0,'out_seconds':4,
                  'decoded_start_sample':0,'speed':1,'loops':0,'internal_cuts':0,'equalization':False,'fade_out_seconds':.1}}
        if edl:manifest['voice_regions']={'sha256':m.sha(edl)}
        provenance=root/'mix.json';provenance.write_text(json.dumps(manifest),encoding='utf-8')
        return {'voice_path':voice_path,'music_path':music_path,'export_path':export,'voice_regions_path':edl,
                'music_source_path':source_path,'music_manifest_path':provenance}

    def audit_fixture(self,root,**options):
        args=self.fixture(root,**options)
        with patch.object(self.module,'measure',return_value={'input_i':'-16','input_tp':'-3'}):
            report=self.module.audit_mix(**args,policy={'require_narration_coverage':not options.get('music_only',False)})
        return report,args

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'Local FFmpeg required')
    def test_real_aac_fixture_matches_final_stems_and_records_input_hashes(self):
        with tempfile.TemporaryDirectory() as folder:
            report,args=self.audit_fixture(Path(folder))
            self.assertTrue(report['passed'],report['blockers'])
            self.assertEqual(report['inputs']['export']['sha256'],self.module.sha(args['export_path']))
            self.assertTrue(report['checks']['encoded_mix_match']['passed'])
            self.assertFalse(report['perceptual_listening']);self.assertFalse(report['remote_inference'])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'Local FFmpeg required')
    def test_music_only_needs_no_fake_voice_stem(self):
        with tempfile.TemporaryDirectory() as folder:
            report,args=self.audit_fixture(Path(folder),music_only=True)
            self.assertTrue(report['passed'],report['blockers'])
            self.assertFalse(report['checks']['narration_presence']['applicable'])
            self.assertNotIn('voice',report['inputs'])
            with patch.object(self.module,'measure',return_value={'input_i':'-16','input_tp':'-3'}):
                required=self.module.audit_mix(**args)
            self.assertIn('narrator_missing',[block['code'] for block in required['blockers']])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'Local FFmpeg required')
    def test_vocal_music_masking_is_blocked_even_when_aac_matches(self):
        with tempfile.TemporaryDirectory() as folder:
            report,_=self.audit_fixture(Path(folder),loud_music=True)
            self.assertIn('voice_music_masking',[block['code'] for block in report['blockers']])
            self.assertTrue(report['checks']['encoded_mix_match']['passed'])

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'Local FFmpeg required')
    def test_export_missing_music_is_blocked_and_metadata_does_not_prove_origin(self):
        with tempfile.TemporaryDirectory() as folder:
            report,args=self.audit_fixture(Path(folder),omit_music_in_export=True)
            self.assertIn('encoded_mix_mismatch',[block['code'] for block in report['blockers']])
            document=self.module.read(args['music_manifest_path']);document['track_sha256']='0'*64
            self.module.write(args['music_manifest_path'],document)
            with patch.object(self.module,'measure',return_value={'input_i':'-10','input_tp':'0'}):
                invalid=self.module.audit_mix(**args)
            codes=[block['code'] for block in invalid['blockers']]
            self.assertIn('music_provenance_invalid',codes)
            self.assertIn('encoded_loudness_out_of_range',codes)
            self.assertIn('encoded_peak_exceeded',codes)

    def test_missing_inputs_fail_closed_and_unknown_policy_is_rejected(self):
        m=self.module
        args=dict(voice_path=None,music_path='missing.wav',export_path='missing.mp4',voice_regions_path=None,
                  music_source_path='missing-source.wav',music_manifest_path='missing.json')
        report=m.audit_mix(**args,policy={'require_narration_coverage':False})
        self.assertFalse(report['passed']);self.assertTrue(report['blockers'])
        with self.assertRaisesRegex(ValueError,'Unknown'):m.audit_mix(**args,policy={'permit_anything':True})

    def narration_fixture(self,root):
        m=self.module;source=self.signal()
        blocks=[{'id':'a','text':'First authorized phrase','start_seconds':0.,'end_seconds':.8},
                {'id':'b','text':'Second authorized phrase','start_seconds':.9,'end_seconds':1.8},
                {'id':'c','text':'Third authorized phrase','start_seconds':1.9,'end_seconds':3.1}]
        placements=[{'id':'c','start':.1,'end':1.3},{'id':'a','start':1.5,'end':2.3},{'id':'b','start':2.6,'end':3.5}]
        source_path=root/'authorized.wav';m.mixer.save(source_path,source)
        source=m.mixer.pcm(source_path);rendered=np.zeros_like(source)
        for row in placements:
            block=next(block for block in blocks if block['id']==row['id'])
            a=round(block['start_seconds']*m.SR);b=round(block['end_seconds']*m.SR)
            rendered[round(row['start']*m.SR):round(row['end']*m.SR)]=source[a:b]*1.8
        voice_path=root/'rendered.wav';m.mixer.save(voice_path,rendered)
        manifest=root/'narrator.json';m.write(manifest,{'status':'complete','audio_sha256':m.sha(source_path),'blocks':blocks})
        edl=root/'edl.json';m.write(edl,{'source_sha256':m.sha(source_path),'blocks':placements})
        return {'voice_path':voice_path,'voice_regions_path':edl,'narration_source_path':source_path,'narration_manifest_path':manifest},rendered

    @unittest.skipUnless(shutil.which('ffmpeg'),'Local FFmpeg required')
    def test_authorized_narration_allows_reordered_complete_blocks_and_peak_control(self):
        m=self.module
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);args,_=self.narration_fixture(root)
            report=m.validate_authorized_narration(**args)
            self.assertTrue(report['passed'],report['blockers'])
            self.assertEqual([block['id'] for block in report['blocks']],['c','a','b'])
            limited=root/'limited.wav'
            m.ffmpeg('-v','error','-i',args['voice_path'],'-af','volume=9dB,aresample=192000,alimiter=limit=0.2:attack=5:release=80:level=false:asc=false:latency=true,aresample=48000','-c:a','pcm_s24le',limited)
            args['voice_path']=limited
            report=m.validate_authorized_narration(**args)
            self.assertTrue(report['passed'],report['blockers'])

    @unittest.skipUnless(shutil.which('ffmpeg'),'Local FFmpeg required')
    def test_authorized_narration_rejects_wrong_voice_missing_block_trim_and_stretch(self):
        m=self.module
        for mistake in ('wrong_voice','missing_block','trim_word','duration_trim','time_stretch','extra_voice'):
            with self.subTest(mistake=mistake),tempfile.TemporaryDirectory() as folder:
                root=Path(folder);args,rendered=self.narration_fixture(root)
                document=m.read(args['voice_regions_path'])
                if mistake=='missing_block':document['blocks'].pop(1)
                elif mistake=='duration_trim':document['blocks'][0]['end']-=.04
                elif mistake=='wrong_voice':rendered=np.roll(rendered,round(.13*m.SR),axis=0)
                elif mistake=='trim_word':rendered[round(.5*m.SR):round(.7*m.SR)]=0
                elif mistake=='extra_voice':rendered[round(3.7*m.SR):]=self.signal(.3)
                else:
                    first=round(.1*m.SR);last=round(1.3*m.SR);original=rendered[first:last].copy()
                    positions=np.minimum(np.arange(len(original))*1.04,len(original)-1)
                    rendered[first:last]=np.column_stack([np.interp(positions,np.arange(len(original)),original[:,channel]) for channel in range(2)])
                m.write(args['voice_regions_path'],document)
                changed=root/'changed.wav';m.mixer.save(changed,rendered);args['voice_path']=changed
                report=m.validate_authorized_narration(**args)
                self.assertFalse(report['passed'],mistake)

    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'Local FFmpeg required')
    def test_mix_audit_enforces_optional_host_narration_binding(self):
        m=self.module
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);args=self.fixture(root)
            host=root/'host-narrator.json'
            m.write(host,{'status':'complete','audio_sha256':m.sha(args['voice_path']),
                         'blocks':[{'id':'a','start_seconds':.2,'end_seconds':1.8},
                                   {'id':'b','start_seconds':2.6,'end_seconds':3.9}]})
            args.update(narration_source_path=args['voice_path'],narration_manifest_path=host)
            with patch.object(m,'measure',return_value={'input_i':'-16','input_tp':'-3'}):
                good=m.audit_mix(**args)
                self.assertTrue(good['passed'],good['blockers'])
                self.assertIn('narration_source',good['inputs'])
                args['voice_path']=args['music_path']
                wrong=m.audit_mix(**args)
            self.assertFalse(wrong['checks']['authorized_narration']['passed'])
            self.assertIn('narration_waveform_mismatch',[item['code'] for item in wrong['blockers']])


if __name__=='__main__':unittest.main()
