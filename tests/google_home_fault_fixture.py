"""Synthetic ASGI fault injection for tests only; no HTML control routes."""


from cham.google_account import Config, MockProvider, create_app


class FaultApp:
    def __init__(self,base_url,db):
        self.provider=MockProvider('synthetic-client')
        self.app=create_app(Config(base_url=base_url,client_id='synthetic-client'),self.provider,db,home_enabled=True)
        self.mode='none'
        self.base_url=base_url
        self.events=[]
    async def __call__(self,scope,receive,send):
        if scope['type']!='http' or scope.get('path')!='/api/memories/confirm' or scope.get('method')!='POST' or self.mode=='none':
            return await self.app(scope,receive,send)
        mode,self.mode=self.mode,'none'
        if mode=='before':
            self.events.append({'mode':mode,'committed':False})
            await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'application/json')]})
            # Deliberately incomplete response -> browser body/network failure, no mutation.
            raise ConnectionResetError('synthetic_before_save_disconnect')
        messages=[]
        async def capture(message): messages.append(message)
        await self.app(scope,receive,capture)
        status=next(m['status'] for m in messages if m['type']=='http.response.start')
        if status!=200:
            for message in messages: await send(message)
            return
        self.events.append({'mode':mode,'committed':True})
        await send({'type':'http.response.start','status':200,'headers':[(b'content-type',b'application/json')]})
        raise ConnectionResetError('synthetic_after_commit_response_loss')
