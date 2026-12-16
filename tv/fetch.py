"""Read only target ABI files from Google's NDK. No downloaded host tools are executed."""
import io
import zipfile
from pathlib import Path
import httpx

URL = 'https://dl.google.com/android/repository/android-ndk-r27c-linux.zip'
ROOT = 'android-ndk-r27c/toolchains/llvm/prebuilt/linux-x86_64/sysroot/usr/'
TARGETS = ['arm-linux-androideabi', 'aarch64-linux-android']
DEST = Path('.local/ndk')


class RangeReader(io.RawIOBase):
    def __init__(self, client):
        self.client = client
        self.length = int(client.head(URL).raise_for_status().headers['content-length'])
        self.pos = self.start = 0
        self.data = b''

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        self.pos = [0, self.pos, self.length][whence] + offset
        return self.pos

    def tell(self):
        return self.pos

    def read(self, size=-1):
        end = self.length if size < 0 else min(self.length, self.pos+size)
        if self.pos >= end:
            return b''
        if not (self.start <= self.pos and end <= self.start + len(self.data)):
            self.start = self.pos
            stop = min(self.length, max(self.pos+512*1024,end))
            with self.client.stream('GET', URL, headers={'Range':f'bytes={self.start}-{stop-1}'}) as r:
                if r.status_code != 206 or r.headers.get('content-range') != f'bytes {self.start}-{stop-1}/{self.length}':
                    raise RuntimeError('NDK exact byte range unavailable')
                self.data = r.read()
        result = self.data[self.pos-self.start:end-self.start]
        self.pos = end
        return result


with httpx.Client(headers={'Accept-Encoding':'identity'}, timeout=45,follow_redirects=True) as client:
    with zipfile.ZipFile(RangeReader(client)) as z:
        names = [f'lib/{abi}/26/{lib}' for abi in TARGETS for lib in
                 ['crtbegin_dynamic.o','crtend_android.o','libc.so','libaaudio.so']]
        names += ['include/aaudio/AAudio.h']
        for name in sorted(names,key=lambda n:z.getinfo(ROOT+n).header_offset):
            data=z.read(ROOT+name)
            dest=DEST/name
            dest.parent.mkdir(parents=True,exist_ok=True)
            dest.write_bytes(data)
            print(name,len(data),flush=True)
