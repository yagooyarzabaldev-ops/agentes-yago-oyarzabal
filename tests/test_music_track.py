"""Meaningful local checks for track identity, sample-zero edits and gentle ducking."""
from pathlib import Path
from contextlib import redirect_stderr
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

try:
    import numpy as np
except ImportError:
    np=None

ROOT=Path(__file__).resolve().parents[1]
SCRIPT_DIR=ROOT/'scripts/musica_opciones'


@unittest.skipIf(np is None,'NumPy is required for local audio tests')
class MusicTrackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0,str(SCRIPT_DIR))
        try:
            spec=importlib.util.spec_from_file_location('tested_music_track',SCRIPT_DIR/'usar_track.py')
            cls.module=importlib.util.module_from_spec(spec);spec.loader.exec_module(cls.module)
        finally:
            sys.path.pop(0)

    def test_ducking_has_bounded_speech_reduction_and_recovers_in_pauses(self):
        rate=self.module.SR
        t=np.arange(6*rate)/rate
        music=np.column_stack((.15*np.sin(2*np.pi*331*t),.12*np.sin(2*np.pi*517*t)))
        voice_signal=.25*np.sin(2*np.pi*173*t)*(((t>=.5)&(t<2))|((t>=3.5)&(t<5)))
        voice=np.column_stack((voice_signal,voice_signal))
        original=voice.copy()
        ducked,summary,envelope=self.module.sidechain(voice,music,-28,2,8,6,20,280)
        self.assertTrue(np.array_equal(voice,original),'The sidechain must not edit its voice source')
        self.assertGreater(summary['speech_reduction_percentiles_db']['p50'],3)
        self.assertLessEqual(summary['measured_maximum_db'],6.01)
        self.assertGreater(summary['pauses_at_least150ms'][1]['recovered_db'],4)
        # Independent RMS measurement of stable speech and the end of a real pause.
        active=slice(round(1.4*rate),round(1.8*rate));pause=slice(round(3.1*rate),round(3.4*rate))
        speech_ratio=np.sqrt(np.mean(ducked[active]**2)/np.mean(music[active]**2))
        pause_ratio=np.sqrt(np.mean(ducked[pause]**2)/np.mean(music[pause]**2))
        self.assertLess(speech_ratio,.71)
        self.assertGreater(pause_ratio,.96)
        self.assertGreater(np.min(np.diff(envelope['seconds'])),0)

    @unittest.skipUnless(shutil.which('ffmpeg'),'Local FFmpeg unavailable')
    def test_excerpt_keeps_decoded_sample_zero_and_exact_prefix(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/'source.wav';excerpt=Path(folder)/'excerpt.wav'
            # Distinct nonperiodic stereo input catches seek offsets, looping and retiming.
            rng=np.random.default_rng(1703)
            values=rng.integers(-9000,9000,(48000,2),dtype=np.int16)
            values[0]=[12345,-23456]
            with wave.open(str(source),'wb') as stream:
                stream.setnchannels(2);stream.setsampwidth(2);stream.setframerate(48000)
                stream.writeframes(values.astype('<i2').tobytes())
            result=self.module.extract_prefix(source,excerpt,24000)
            expected=values[:24000].astype(float)/32768
            np.testing.assert_array_equal(result,expected)
            self.assertEqual(len(result),24000)

    def test_short_source_rejected_before_creating_outputs(self):
        with tempfile.TemporaryDirectory() as folder:
            output=Path(folder)/'must-not-exist';work=Path(folder)/'also-must-not-exist'
            def metadata(path,kind='audio'):
                return {'track.wav':2,'voice.wav':3,'video.mp4':3}[Path(path).name]
            args=['--track','track.wav','--voice','voice.wav','--video','video.mp4',
                  '--output-dir',str(output),'--work-dir',str(work),'--rights-note','Test fixtures']
            messages=io.StringIO()
            with patch.object(self.module,'duration',side_effect=metadata),redirect_stderr(messages):
                with self.assertRaises(SystemExit) as error:self.module.main(args)
            self.assertEqual(error.exception.code,2)
            self.assertIn('Track is shorter than the video',messages.getvalue())
            self.assertFalse(output.exists());self.assertFalse(work.exists())

    def test_default_profile_requires_mode_and_exact_hash(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);asset=root/'private.mp3';asset.write_bytes(b'owned source fixture')
            profile=root/'profile.json'
            profile.write_text(json.dumps({'music':{'mode':'user_track','asset_path':'private.mp3',
                                                    'source_sha256':self.module.sha(asset)}}),encoding='utf-8')
            selected,metadata=self.module.resolve_track(None,profile,root)
            self.assertEqual(selected,asset);self.assertEqual(metadata['selection'],'profile_default')
            asset.write_bytes(b'changed source')
            with self.assertRaisesRegex(ValueError,'SHA256'):self.module.resolve_track(None,profile,root)
            profile.write_text('{"music":{"mode":"synthesis"}}',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'not user_track'):self.module.resolve_track(None,profile,root)
            selected,metadata=self.module.resolve_track(asset,profile,root)
            self.assertEqual(selected,asset);self.assertEqual(metadata['selection'],'explicit_cli_override')

    def test_phrase_hold_prevents_syllable_gaps_from_pumping_music(self):
        rate=self.module.SR;t=np.arange(5*rate)/rate
        music=np.column_stack((.1*np.sin(2*np.pi*293*t),.1*np.sin(2*np.pi*419*t)))
        phrase=((t>=.4)&(t<3.4));syllable=((t-.4)%.20)<.12
        source=.24*np.sin(2*np.pi*181*t)*phrase*syllable
        voice=np.column_stack((source,source))
        _,_,plain=self.module.sidechain(voice,music,-27,1.8,10,4.5,25,320,0)
        _,summary,held=self.module.sidechain(voice,music,-27,1.8,10,4.5,25,320,180)
        inside=slice(80,300)
        old_variation=np.abs(np.diff(plain['smoothed_reduction_db'][inside])).sum()
        new_variation=np.abs(np.diff(held['smoothed_reduction_db'][inside])).sum()
        self.assertLess(new_variation,old_variation*.1)
        self.assertLess(held['smoothed_reduction_db'][-1],.15,'Long phrase pauses must still recover')
        self.assertLessEqual(summary['measured_maximum_db'],4.51)

    def test_regions_anticipate_hold_syllable_gaps_and_fully_recover(self):
        rate=self.module.SR;t=np.arange(3*rate)/rate
        music=np.column_stack((.08*np.sin(2*np.pi*700*t),.08*np.sin(2*np.pi*900*t)))
        source=.25*np.sin(2*np.pi*1100*t)*((t>=.6)&(t<1.8))*(((t-.6)%.24)<.14)
        voice=np.column_stack((source,source));original=voice.copy()
        regions=[{'id':'phrase','start':.6,'end':1.8}]
        floor,calibration=self.module.phrase_floor(voice,music,regions)
        depth=calibration['blocks'][0]['floor_db']
        self.assertEqual(floor[round(.48*rate)],0)
        self.assertAlmostEqual(floor[round(.54*rate)],depth/2,places=8)
        np.testing.assert_allclose(floor[round(.6*rate):round(1.8*rate)+1],depth,atol=1e-10)
        self.assertAlmostEqual(floor[round(1.95*rate)],depth/2,places=8)
        self.assertEqual(floor[round(2.1*rate)],0)
        ducked,summary,_=self.module.sidechain(voice,music,-28,2,8,6,20,280,voice_regions=regions)
        np.testing.assert_array_equal(voice,original)
        inside=slice(round(.6*rate),round(1.8*rate))
        np.testing.assert_allclose(ducked[inside],music[inside]*10**(-depth/20),atol=1e-12)
        self.assertGreaterEqual(summary['separation_before_fade_master']['blocks'][0]['statistics']['fullband_lead_db']['minimum'],13.99)
        # The same music samples remain in order, including sample zero and gaps.
        self.assertEqual(len(ducked),len(music))
        np.testing.assert_array_equal(ducked[:round(.48*rate)],music[:round(.48*rate)])

    def test_phrase_calibration_protects_speech_band_not_only_overall_rms(self):
        rate=self.module.SR;t=np.arange(2*rate)/rate
        spoken=.3*np.sin(2*np.pi*100*t)+.026*np.sin(2*np.pi*1000*t)
        voice=np.column_stack((spoken,spoken))
        song=.04*np.sin(2*np.pi*1000*t);music=np.column_stack((song,song))
        regions=[{'id':'low_voice','start':.3,'end':1.4}]
        before=self.module.voice_music_separation(voice,music,regions)['blocks'][0]['statistics']
        self.assertGreater(before['fullband_lead_db']['minimum'],16)
        self.assertLess(before['speechband_lead_db']['minimum'],-3)
        floor,calibration=self.module.phrase_floor(voice,music,regions)
        self.assertGreater(calibration['blocks'][0]['floor_db'],17)
        after=self.module.voice_music_separation(voice,music*10**(-floor[:,None]/20),regions)
        self.assertAlmostEqual(after['blocks'][0]['statistics']['speechband_lead_db']['minimum'],14,places=7)

    def test_phrase_floor_caps_attenuation_and_reports_low_band_exclusion(self):
        rate=self.module.SR;t=np.arange(2*rate)/rate
        voice_signal=.06*np.sin(2*np.pi*1000*t)
        voice=np.column_stack((voice_signal,voice_signal))
        song=.3*np.sin(2*np.pi*1000*t);music=np.column_stack((song,song))
        regions=[{'id':'loud_song','start':.2,'end':1.7}]
        _,calibration=self.module.phrase_floor(voice,music,regions)
        self.assertEqual(calibration['blocks'][0]['floor_db'],18)
        self.assertTrue(calibration['blocks'][0]['limited_by_maximum'])
        # Keep the activity decision tied to the normalized clean reference,
        # even when final mastering raises the whole mix by a constant amount.
        voice[round(.6*rate):round(.8*rate)]=.04*np.sin(2*np.pi*100*t[round(.6*rate):round(.8*rate),None])
        report=self.module.voice_music_separation(voice*2,music*2,regions,activity_voice=voice)
        self.assertGreater(report['blocks'][0]['excluded_speechband_windows'],0)
        self.assertIsNotNone(report['blocks'][0]['statistics']['speechband_lead_db'])

    def test_voice_regions_use_final_coordinates_and_reject_invalid_edl(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'edl.json'
            path.write_text(json.dumps({'blocks':[{'id':'one','start':1,'end':2,'source_start':20,'source_end':21}]}),encoding='utf-8')
            self.assertEqual(self.module.load_voice_regions(path,3),[{'id':'one','start':1.,'end':2.}])
            for blocks in ([{'start':0,'end':float('nan')}],
                           [{'start':0,'end':2},{'start':1,'end':3}],
                           [{'start':2,'end':4}]):
                path.write_text(json.dumps({'blocks':blocks}),encoding='utf-8')
                with self.assertRaises(ValueError):self.module.load_voice_regions(path,3)

    @unittest.skipUnless(shutil.which('ffmpeg'),'Local FFmpeg unavailable')
    def test_fixed_peak_master_keeps_alignment_and_stable_nonpeak_gain(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);logs=root/'logs';logs.mkdir()
            rng=np.random.default_rng(8802)
            values=np.column_stack([np.convolve(rng.normal(0,.015,3*48000),np.ones(5)/5,mode='same') for _ in range(2)])
            values[24000]=[.7,-.65]
            source=root/'raw.wav';destination=root/'master.wav'
            self.module.save(source,values)
            metrics,method=self.module.fixed_master(source,destination,logs,target=-25)
            decoded=self.module.pcm(destination)
            self.assertEqual(len(decoded),len(values))
            x=values[:,0];y=decoded[:,0]
            size=1<<(2*len(x)-1).bit_length()
            correlation=np.fft.irfft(np.fft.rfft(y,size)*np.conj(np.fft.rfft(x,size)),size)
            candidates=np.r_[correlation[-480:],correlation[:481]]
            self.assertEqual(int(np.argmax(candidates))-480,0,'Limiter lookahead must be compensated')
            stable=slice(48000,120000)
            gain=float(np.dot(x[stable],y[stable])/np.dot(x[stable],x[stable]))
            self.assertAlmostEqual(20*np.log10(gain),method['constant_gain_db'],delta=.1)
            self.assertLess(float(metrics['input_tp']),-2.5)

    @unittest.skipUnless(shutil.which('ffmpeg'),'Local FFmpeg unavailable')
    def test_voice_only_peak_control_never_modulates_music_bus(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);logs=root/'logs';logs.mkdir()
            rate=self.module.SR;t=np.arange(3*rate)/rate
            rng=np.random.default_rng(7831)
            spoken=np.convolve(rng.normal(0,.10,len(t)),np.ones(5)/5,mode='same')
            spoken[24000:24008]=.75;spoken[91000:91008]=-.72
            voice=np.column_stack((spoken,spoken*.97))
            music=np.column_stack((.065*np.sin(2*np.pi*317*t),.055*np.sin(2*np.pi*457*t)))
            source=root/'voice.wav';master=root/'master.wav';self.module.save(source,voice)
            _,method=self.module.voice_only_master(source,music,master,root,logs)
            self.assertFalse(method['bus_dynamic_processing'])
            rendered_music=self.module.pcm(root/'musica_final.wav')
            gain=10**(method['music_gain_after_sidechain_db']/20)
            np.testing.assert_allclose(rendered_music,music*gain,atol=1.3e-7,rtol=0,
                                       err_msg='Voice peaks must not add gain movement to music')
            rendered_voice=self.module.pcm(root/'voz_final.wav')
            rendered_master=self.module.pcm(master)
            np.testing.assert_allclose(rendered_master,rendered_voice+rendered_music,atol=3e-7,rtol=0,
                                       err_msg='The final bus must be a linear sum')
            self.assertEqual(len(rendered_voice),len(voice))
            size=1<<(2*len(t)-1).bit_length()
            correlation=np.fft.irfft(np.fft.rfft(rendered_voice[:,0],size)*np.conj(np.fft.rfft(voice[:,0],size)),size)
            self.assertEqual(int(np.argmax(np.r_[correlation[-480:],correlation[:481]]))-480,0)


if __name__=='__main__':unittest.main()
