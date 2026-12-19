"""Version-local static assets with bounded reads and safe path resolution."""
from __future__ import annotations

import asyncio
import hashlib
import mimetypes
from pathlib import Path
from urllib.parse import unquote,urlsplit

from ._sdk import Response


class AssetBinding:
    def __init__(self, source, config, max_bytes=1024*1024):
        source=Path(source).resolve()
        self.root=source.joinpath(config['directory'])
        inside=self.root.resolve().is_relative_to(source)
        symlink=any(parent.is_symlink() for parent in (self.root,*self.root.parents) if parent!=source and parent.is_relative_to(source))
        if not inside or symlink or not self.root.is_dir():
            raise ValueError('assets directory must be a real directory inside the project')
        self.spa=config.get('not_found_handling')=='spa'
        self.max_bytes=max_bytes

    async def fetch(self, request):
        if request.method not in ('GET','HEAD'):
            return Response.text('Method Not Allowed',status=405,headers={'allow':'GET, HEAD'})
        path=unquote(urlsplit(request.url).path)
        parts=Path(path.lstrip('/')).parts
        if '\\' in path or '\x00' in path or any(p.startswith('.') for p in parts):
            return Response.text('Not Found',status=404)
        file=self.root
        for part in parts:
            file=file/part
            if file.is_symlink(): return Response.text('Not Found',status=404)
        if file.is_dir(): file=file/'index.html'
        if not file.is_file():
            if not self.spa: return Response.text('Not Found',status=404)
            file=self.root/'index.html'
        if file.is_symlink() or not file.is_file() or not file.resolve().is_relative_to(self.root.resolve()):
            return Response.text('Not Found',status=404)
        if file.stat().st_size>self.max_bytes:
            return Response.text('Asset exceeds the configured response limit',status=413)
        data=await asyncio.to_thread(file.read_bytes)
        etag='"'+hashlib.sha256(data).hexdigest()+'"'
        mime='text/javascript' if file.suffix in ('.js','.mjs') else mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
        headers={'content-type':mime,'etag':etag,'cache-control':'public, max-age=0, must-revalidate','x-content-type-options':'nosniff'}
        if request.headers.get('if-none-match')==etag:
            return Response(status=304,headers=headers)
        headers['content-length']=str(len(data))
        return Response(b'' if request.method=='HEAD' else data,headers=headers)
