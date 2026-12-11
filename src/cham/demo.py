"""Public mock-only entry. Fresh temporary data; no credentials or existing DB arguments."""
import argparse
import json
from pathlib import Path
import socket
import tempfile

from .google_account import Config, MockProvider, create_app


def main():
    parser=argparse.ArgumentParser(description='CHAM loopback demo: synthetic accounts and fresh temporary data')
    parser.add_argument('--port',type=int,default=0)
    args=parser.parse_args()
    if args.port in (18768,18781,11434): raise SystemExit('protected_port')
    sock=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    sock.bind(('127.0.0.1',args.port))
    base='http://127.0.0.1:'+str(sock.getsockname()[1])
    config=Config(base_url=base,client_id='synthetic-client')
    provider=MockProvider(config.client_id)
    directory=Path(tempfile.mkdtemp(prefix='cham-demo-synthetic-'))
    app=create_app(config,provider,directory/'synthetic.sqlite3',home_enabled=True)
    print(json.dumps({'url':base,'mode':provider.mode,'data':'fresh temporary synthetic SQLite'},ensure_ascii=False),flush=True)
    import uvicorn
    try: uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=sock.getsockname()[1],log_level='warning',access_log=False)).run(sockets=[sock])
    finally: sock.close()


if __name__=='__main__': main()
