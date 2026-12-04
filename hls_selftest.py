"""Bounded HLS download/remux self-test using a synthetic, local-only fixture."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading

_LOCK = threading.Lock()

class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def _run(program, *args):
    # Do not let environment proxy settings redirect the loopback test.
    env = {k: v for k, v in os.environ.items() if k.lower() not in ('http_proxy','https_proxy','all_proxy','no_proxy')}
    result = subprocess.run([program, *map(str,args)], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=30, env=env)
    if result.returncode:
        raise ValueError('HLS self-test failed at FFmpeg/FFprobe step')
    return result.stdout


def _video_hash(path):
    data = _run('ffmpeg','-nostdin','-v','error','-i',path,'-map','0:v:0',
                '-an','-pix_fmt','yuv420p','-c:v','rawvideo','-threads','1','-f','rawvideo','-')
    return hashlib.sha256(data).hexdigest()


def run_selftest():
    if not _LOCK.acquire(blocking=False):
        raise ValueError('HLS self-test already running')
    try:
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise ValueError('FFmpeg / FFprobe unavailable')
        with tempfile.TemporaryDirectory(prefix='remi-hls-') as temp:
            root=Path(temp); src=root/'original.mp4'; dst=root/'result.mp4'; public=root/'hls'; public.mkdir()
            _run('ffmpeg','-nostdin','-v','error','-y','-f','lavfi','-i','testsrc2=size=320x180:rate=12',
                 '-f','lavfi','-i','sine=frequency=440:sample_rate=44100','-t','4','-c:v','libx264',
                 '-threads','1','-pix_fmt','yuv420p','-g','12','-sc_threshold','0','-c:a','aac',src)
            _run('ffmpeg','-nostdin','-v','error','-y','-i',src,'-c','copy','-f','hls','-hls_time','1',
                 '-hls_playlist_type','vod','-hls_segment_filename',public/'part%03d.ts',public/'index.m3u8')
            with ThreadingHTTPServer(('127.0.0.1',0),partial(QuietHandler,directory=str(public))) as server:
                thread=threading.Thread(target=server.serve_forever,daemon=True); thread.start()
                try:
                    _run('ffmpeg','-nostdin','-v','error','-y','-protocol_whitelist','http,tcp',
                         '-rw_timeout','5000000','-i',f'http://127.0.0.1:{server.server_port}/index.m3u8',
                         '-map','0:v:0','-map','0:a:0','-c','copy','-movflags','+faststart',dst)
                finally:
                    server.shutdown(); thread.join(timeout=2)
            probe=json.loads(_run('ffprobe','-v','error','-show_entries','stream=codec_name,codec_type:format=duration','-of','json',dst))
            codecs={s['codec_type']:s['codec_name'] for s in probe['streams']}
            duration=float(probe['format']['duration'])
            segments=len(list(public.glob('*.ts')))
            if codecs!={'video':'h264','audio':'aac'} or not 3.8<=duration<=4.3 or segments<2 or _video_hash(src)!=_video_hash(dst):
                raise ValueError('HLS self-test integrity check failed')
            return {'segments':segments,'duration':round(duration,2),'bytes':dst.stat().st_size,'video_hash_match':True,'codecs':codecs}
    finally:
        _LOCK.release()

if __name__=='__main__':
    print(json.dumps(run_selftest(),ensure_ascii=False))
