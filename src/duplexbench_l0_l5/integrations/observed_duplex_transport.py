"""Native WS defaults with close diagnostics; no reconnect or input replay."""
import json,time,os

def connector(output):
    async def connect(url):
        import websockets
        ws=await websockets.connect(url,max_size=64<<20,
                                    ping_timeout=float(os.environ.get('DUPLEXBENCH_WS_PING_TIMEOUT','20')))
        class Observed:
            count=0
            last_received=time.monotonic()
            def record(self,operation,error):
                def reason(v):
                    if v is None:return None
                    return {'code':getattr(v,'code',None),'reason':getattr(v,'reason',None)}
                item=dict(operation=operation,error_type=type(error).__name__,error=str(error),
                    received_close=reason(getattr(error,'rcvd',None)),sent_close=reason(getattr(error,'sent',None)),
                    cause=repr(error.__cause__),messages=self.count,last_received_age_s=time.monotonic()-self.last_received,
                    latency_s=getattr(ws,'latency',None),at=time.time())
                with(output/'websocket_close_diagnostic.jsonl').open('a')as f:f.write(json.dumps(item)+'\n')
            async def recv(self):
                try:
                    value=await ws.recv();self.count+=1;self.last_received=time.monotonic();return value
                except Exception as exc:self.record('recv',exc);raise
            async def send(self,value):
                try:return await ws.send(value)
                except Exception as exc:self.record('send',exc);raise
            async def close(self):return await ws.close()
        return Observed()
    return connect
