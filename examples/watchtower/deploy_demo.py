"""Deploy the complete local showcase, isolated previews, and docs.

Run with the Python interpreter used for Hoshiko:
  python examples/watchtower/deploy_demo.py --data-dir /path/to/data
Credentials are generated into the server's private data directory, never the source tree.
"""
from __future__ import annotations
import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit

from hoshiko.cli import management_request


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir',type=Path,required=True)
    parser.add_argument('--console-url',default='http://127.0.0.1:8788')
    args=parser.parse_args();data=args.data_dir.resolve();examples=Path(__file__).resolve().parent.parent
    private=data/'demo';private.mkdir(mode=0o700,exist_ok=True)
    credential_file=private/'watchtower-credentials.json'
    if credential_file.exists():credentials=json.loads(credential_file.read_text())
    else:
        credentials={'access_code':secrets.token_urlsafe(18),'signing_key':secrets.token_hex(32),'preview_key':secrets.token_hex(32)}
        write_private(credential_file,json.dumps(credentials))
    access_file=private/'watchtower-access.txt';write_private(access_file,credentials['access_code']+'\n')
    def call(op,**fields):return management_request(data,{'op':op,**fields})
    def cli(*argv):
        result=subprocess.run([sys.executable,'-m','hoshiko',*map(str,argv)],capture_output=True,text=True)
        if result.returncode:raise RuntimeError(result.stderr)
    for name in ('watchtower-intel','watchtower'):
        print('Deploying '+name,flush=True)
        cli('deploy',examples/name,'--data-dir',data,'--no-index')
    def active(name):return next(app for app in call('status')['apps'] if app['name']==name)
    def wait(job):
        until=time.monotonic()+120
        while time.monotonic()<until:
            result=call('job_poll',id=job)
            if result['done']:
                if not result.get('ok'):raise RuntimeError(result.get('error','Deployment failed'))
                return result
            time.sleep(.2)
        raise TimeoutError('Deployment job did not finish')
    for name,key in (('watchtower',credentials['signing_key']),):
        for secret,value in (('RECEIPT_KEY',key),('ACCESS_CODE',credentials['access_code'])):
            call('secret_put',app=name,name=secret,value=value)
    for parent in ('watchtower-intel','watchtower'):
        print('Creating isolated preview for '+parent,flush=True)
        job=call('preview_manage',app=parent,action='create',name='review',version=active(parent)['version'])['job'];wait(job)
    docs_url=args.console_url.rstrip('/')+'/docs/';preview_url=active('watchtower--review')['default_url']
    for name,environment,service in (('watchtower','Local security lab','watchtower-intel'),('watchtower--review','Isolated review environment','watchtower-intel--review')):
        snapshot=call('configuration_get',app=name);config=snapshot['configuration']
        config['vars'].update(REGION=environment,DOCS_URL=docs_url,CONSOLE_URL=args.console_url,PREVIEW_URL=preview_url)
        config['services']=[{'binding':'INTEL','service':service}]
        wait(call('configuration_deploy',app=name,version=snapshot['version'],configuration=config)['job'])
    for secret,value in (('RECEIPT_KEY',credentials['preview_key']),('ACCESS_CODE',credentials['access_code'])):
        call('secret_put',app='watchtower--review',name=secret,value=value)
    # Synchronize the source manifest after configuring the deployment through the management API.
    cli('config','pull','--project',examples/'watchtower','--data-dir',data,'--force')
    main_url=active('watchtower')['default_url'];listener=urlsplit(call('status')['url'])
    def request(url,method,path,payload=None,cookie=None):
        target=urlsplit(url);connection=http.client.HTTPConnection(listener.hostname,listener.port,timeout=30)
        headers={'host':target.netloc,'content-type':'application/json'}
        if cookie:headers['cookie']=cookie
        connection.request(method,path,body=json.dumps(payload).encode() if payload is not None else None,headers=headers)
        response=connection.getresponse();body=response.read();out=(response.status,dict(response.getheaders()),json.loads(body))
        connection.close();return out
    status,headers,_=request(main_url,'POST','/api/session',{'code':credentials['access_code']})
    if status!=200:raise RuntimeError('Workspace sign-in failed')
    cookie=next(value for key,value in headers.items() if key.lower()=='set-cookie').split(';',1)[0]
    current=request(main_url,'GET','/api/state',cookie=cookie)[2]
    if not current['incidents']:
        samples=[('Unusual sign-in sequence','Credential abuse','Multiple failed sign-ins followed by a successful login from a new device.'),('Development credential in a test log','Exposed secret','Synthetic test data: a fake credential was detected in a sample application log.'),('Traffic spike on the login route','Unusual traffic','A local simulation of repeated login requests from one test client.')]
        for title,category,summary in samples:
            status,_,_=request(main_url,'POST','/api/incidents',dict(title=title,category=category,summary=summary),cookie)
            if status!=202:raise RuntimeError('Sample incident submission failed')
    until=time.monotonic()+30
    while time.monotonic()<until:
        state=request(main_url,'GET','/api/state',cookie=cookie)[2]
        if state['incidents'] and all(v['status']=='resolved' for v in state['incidents']):break
        time.sleep(.3)
    else:raise RuntimeError('Seed workflows did not resolve')
    request(main_url,'POST','/api/alarm',{},cookie)
    request(main_url,'POST','/api/dead-letter',{},cookie)
    call('trigger_scheduled',app='watchtower');call('trigger_scheduled',app='watchtower--review')
    token_name='demo-watchtower-reader';token_file=private/'watchtower-reader.token'
    names={entry['name'] for entry in call('token_list')['tokens']}
    if token_name not in names:
        token=call('token_create',name=token_name,policy={'watchtower':['read']})['token']
        write_private(token_file,token+'\n')
    print(json.dumps({'watchtower':main_url,'docs':docs_url,'isolated_preview':preview_url,
                      'access_code_file':str(access_file),'reader_token_file':str(token_file),'seeded_incidents':len(state['incidents'])},indent=2))


def write_private(path,value):
    descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
    os.fchmod(descriptor,0o600)
    with os.fdopen(descriptor,'w') as file:file.write(value)


if __name__=='__main__':main()
