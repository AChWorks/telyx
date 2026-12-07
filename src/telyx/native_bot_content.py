# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (c) 2026 AChWorks contributors.
# Original project: https://github.com/AChWorks/telyx
# Additional attribution terms: see NOTICE.

"""Bot API content conversion and one shared typed multipart transport."""
from contextlib import AsyncExitStack
from pydantic import BaseModel
from .config import TelyxError
from .models import RichMediaBlock, RichEmbeddedMedia


class ContentFiles:
    """Allocate native attachment names from validated sources, never paths."""

    def __init__(self, *, uploads=True, urls=True):
        self.allow_uploads=uploads
        self.allow_urls=urls
        self.files=[]

    def source(self, source):
        if source.file_id is not None:
            return source.file_id
        if source.url is not None:
            if not self.allow_urls:
                raise TelyxError("provider_cached_media_required",effect_dispatched=False)
            return source.url
        if not self.allow_uploads:
            raise TelyxError("provider_upload_unavailable",effect_dispatched=False)
        name=f"content{len(self.files)}"
        self.files.append((name,source.upload))
        return "attach://"+name

    def media(self, kind, source):
        return {"type":kind,"media":self.source(source)}

    def rich(self, content):
        def visit(value):
            if isinstance(value,RichMediaBlock):
                result={"type":value.type,value.type:self.media(value.type,value.media)}
                if value.caption is not None:
                    result["caption"]=visit(value.caption)
                return result
            if isinstance(value,RichEmbeddedMedia):
                return {"id":value.id,"media":self.media(value.type,value.media)}
            if isinstance(value,BaseModel):
                return {k:visit(getattr(value,k)) for k in type(value).model_fields
                        if getattr(value,k) is not None}
            if isinstance(value,list):
                return [visit(item) for item in value]
            return value
        return visit(content)

    async def call(self,api,method,*,before_submit,**params):
        if not self.files:
            before_submit()
            return await api.call(method,**params)
        async with AsyncExitStack() as stack:
            uploads=[]
            for field,item in self.files:
                stream=await stack.enter_async_context(item.open_content())
                uploads.append((field,item.filename,stream,item.content_ref.size))
            before_submit()
            return await api.call_files(method,uploads,**params)
