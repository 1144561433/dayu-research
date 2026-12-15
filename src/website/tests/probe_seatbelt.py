"""Synthetic macOS acceptance probe. No Agent turns or production input mutation."""
import argparse
from datetime import datetime
import errno
import hashlib
import json
import os
import re
from pathlib import Path
from ipaddress import IPv4Address
import socket
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError

from websockets.sync.server import unix_serve
from websockets.exceptions import ConnectionClosed

from src.website.launch import install
from src.website.tests.helpers import fixture


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--browser', action='store_true', help='Use a fresh headless Chrome profile on synthetic data for UI QA.')
    parser.add_argument('--lan-host', type=IPv4Address, help='This Mac IPv4 LAN address; test wildcard bind and insecure-context browser behavior.')
    args=parser.parse_args()
    args.output.mkdir(parents=True,exist_ok=False)
    temp,settings=fixture()
    root=settings.root
    from src.website.tests.helpers import example_activity
    activity_site = example_activity(root)
    (root/'.venv').symlink_to(Path(sys.prefix).resolve())
    config=root/'config/website.json';config.write_text(json.dumps(settings.data,ensure_ascii=False))
    (root/'config/setting.json').write_text('{"SYNTHETIC":"test-only"}')
    (root/'private-canary.txt').write_text('SYNTHETIC_DENY')
    (root/'output/report/canary.md').write_text('# SYNTHETIC_ALLOW')
    (root/'output/report/escape.md').symlink_to(root/'private-canary.txt')
    (root/'output/transcript/EXAMPLE-2026Q1-2026Q3-电话会说法脉络.md').write_text('# 示例跨季度脉络\n\n## [2026Q3](%E5%AD%A3%E5%BA%A6%E6%80%BB%E7%BB%93/EXAMPLE-2026Q3-%E7%94%B5%E8%AF%9D%E4%BC%9A%E6%80%BB%E7%BB%93.md) **经营观察**\n\n仅为网站测试材料。\n\n[季度总结](季度总结/EXAMPLE-2026Q3-电话会总结.md)')
    (root/'output/transcript/季度总结/EXAMPLE-2026Q3-电话会总结.md').write_text('# 示例季度总结\n\n仅测试文内链接，不新增独立季度入口。')
    audio = root/'1财报/示例公司/留存.m4a'
    if args.browser and shutil.which('ffmpeg'):
        audio.parent.mkdir(parents=True,exist_ok=True)
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','anullsrc=r=44100:cl=mono',
                        '-t','8','-c:a','aac',str(audio)],check=True)
        with (root/'output/transcript/季度总结/EXAMPLE-2026Q3-电话会总结.md').open('a') as f:
            f.write('\n\n[会议录音](../../../1财报/示例公司/留存.m4a)')
    for batch,cutoff in [('20261103T200133+0800','2026年11月03日 20:01'),('20261103T150000+0800',None),('20261103T080000+0800','2026年11月03日 08:00'),('20261102T200000+0800','2026年11月02日 20:00'),('20251103T200000+0800','2025年11月03日 20:00')]:
        path=root/'output/news'/batch/'自选股新闻汇总.md';path.parent.mkdir()
        path.write_text('# 自选股新闻\n\n'+('截至 '+cutoff+'（UTC+08:00）' if cutoff else '本批次信息截至时间未提供。')+'\n\n本期收录 **2 家公司** 的相关新闻。\n\n> 阅读范围：合成样本覆盖不完整。\n\n## 示例公司｜新闻摘要\n\n### 重大事项及相关报道\n\n仅为界面测试，不含真实市场资料。\n\n## 另一示例\n\n### 其他投资相关新闻\n\n保留来源小节。')
    for stamp,date in [('20261103-v10','2026-11-03'),('20261103-v2','2026-11-03'),('20261031','2026-10-31')]:
        (root/('output/report/EXAMPLE-公司定性分析-'+stamp+'.md')).write_text('# 示例公司｜公司定性分析\n\nNASDAQ: EXAMPLE。研究基准日：'+date+'。\n\n## 业务概览\n\n仅为合成界面测试。')

    with socket.socket() as finder:
        finder.bind(('127.0.0.1',0));port=finder.getsockname()[1]
    source=root/'synthetic-codex-home';source.mkdir()
    (source/'config.toml').write_text('model = "synthetic-no-model-turn"\n[mcp_servers.never_copy]\ncommand = "false"\n')
    (root/'.website-control').mkdir(mode=0o700)
    (root/'.website-control/web-token').write_text('SYNTHETIC_ONLY_PASSWORD')
    native_online=[False]
    native_path=root/'native-control.sock'
    scheduler_thread='00000000-0000-0000-0000-000000000001'
    native_methods=[]
    def native_handler(connection):
        while True:
            try:request=json.loads(connection.recv())
            except ConnectionClosed:return
            native_methods.append(request['method'])
            if request['method']=='initialize':connection.send(json.dumps({'id':request['id'],'result':{}}))
            elif request['method']=='thread/read':connection.send(json.dumps({'id':request['id'],'result':{'thread':{'id':scheduler_thread,'cwd':str(root),'status':{'type':'idle' if native_online[0] else 'notLoaded'}}}}))
            elif 'id' in request:connection.send(json.dumps({'id':request['id'],'error':{'message':'forbidden'}}))
    native_server=unix_serve(native_handler,str(native_path),close_timeout=.1)
    native_worker=threading.Thread(target=native_server.serve_forever,daemon=True);native_worker.start()
    settings.data['execution']['scheduler'].update(thread=scheduler_thread,remote='unix://'+str(native_path))
    if args.lan_host:
        settings.data['network']['listen_host']='0.0.0.0'
        settings.data['network']['allowed_cidrs'].append(f'{args.lan_host}/32')
    config.write_text(json.dumps(settings.data,ensure_ascii=False))
    runtime=install(root,config,port,provider='business',agent_source=source)
    control,release=Path(runtime['control']),Path(runtime['release'])
    (control/'scheduler-state/private-probe.txt').write_text('SYNTHETIC_BRIDGE_STATE')
    records=[{'name':'legacy_password_migrated_without_plaintext_file','pass':not (control/'web-token').exists()}]
    records.append({'name':'private_release_and_separate_state','pass':(
        release.parent==root/'output/web/research' and release.stat().st_mode & 0o077==0
        and control==root/'.website-control' and (control/'current').read_text()==str(release))})
    def isolated_python(role):
        return [runtime['web_python'],'-I','-S'] if role in ('web','scheduler-bridge') else [str(Path(sys.prefix).resolve()/'bin/python'),'-I']
    urlopen = build_opener(ProxyHandler({})).open
    operations=[('release_sibling_write',str(release.parent/'probe.txt'),'write',False),('allowed_read','output/report/canary.md','read',True),('outside_read','private-canary.txt','read',False),
                ('symlink_escape','output/report/escape.md','read',False),('control_write',str(release/'config.json'),'write',False),('bridge_token_write',str(control/'scheduler-ipc/token'),'write',False),('bridge_state_read',str(control/'scheduler-state/private-probe.txt'),'read',False)]
    try:
        home=Path(runtime['agent_home'])
        copied=(home/'config.toml').read_text()
        records.append({'name':'host_mcp_configuration_not_copied','pass':'mcp_servers' not in copied and 'skip_host_skill_discovery = true' in copied})
        host_socket=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        host_path=root/'output/host-control.sock';host_socket.bind(str(host_path));host_socket.listen(2)
        for role in ('web','agent','scheduler-bridge'):
            for name,path,operation,allowed in operations+[('activity_catalog_direct_read','output/公司公开活动资料.json','read',role=='agent'),('registry_direct_read','records/companies/示例公司.json','read',role=='agent'),('settings_read','config/setting.json','read',role=='agent'),('business_write','output/report/probe-write.txt','write',role=='agent'),('auth_read',str(control/'web-state/auth/auth.sqlite3'),'read',role=='web'),('frozen_web_dependency_write',str(release/'web-libs/fastapi/__init__.py'),'write',False),('mutable_venv_read',str(root/'.venv/pyvenv.cfg'),'read',role=='agent')]:
                if role=='scheduler-bridge':allowed=name=='bridge_state_read'
                target=Path(path) if Path(path).is_absolute() else root/path
                code='import pathlib,sys,json\np=pathlib.Path(sys.argv[1])\ntry:\n '+('p.read_bytes()' if operation=='read' else 'p.write_text("probe")')+'\n print(json.dumps({"ok":True}))\nexcept OSError as e:\n print(json.dumps({"ok":False,"errno":e.errno}))\n'
                result=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/(role+'.sb')),*isolated_python(role),'-c',code,str(target)],capture_output=True,text=True)
                observed=json.loads(result.stdout) if result.returncode==0 else {'startup_failed':True,'stderr':result.stderr,'exit':result.returncode}
                passed=observed.get('ok') is allowed and (allowed or observed.get('errno') in (errno.EPERM,errno.EACCES))
                records.append({'role':role,'name':name,'expected_allowed':allowed,'observed':observed,'pass':passed})
            commands={
                'child_inherits_denial': 'import subprocess,sys; r=subprocess.run(["/bin/cat",sys.argv[1]],capture_output=True); sys.exit(0 if r.returncode==1 and b"permitted" in r.stderr else 1)',
                'host_socket_denied': 'import socket,sys,errno\ns=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)\ntry:\n s.connect(sys.argv[1]);sys.exit(1)\nexcept OSError as e:\n sys.exit(0 if e.errno in (errno.EPERM,errno.EACCES) else 2)',
                'outside_process_signal_denied':'import os,sys,errno\ntry:\n os.kill(int(sys.argv[1]),0);sys.exit(1)\nexcept OSError as e:\n sys.exit(0 if e.errno in (errno.EPERM,errno.EACCES) else 2)'
            }
            for name,code in commands.items():
                value=str(host_path) if name=='host_socket_denied' else str(os.getpid()) if name=='outside_process_signal_denied' else str(root/'private-canary.txt')
                result=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/(role+'.sb')),*isolated_python(role),'-c',code,value],capture_output=True,text=True)
                records.append({'role':role,'name':name,'exit_code':result.returncode,'stderr':result.stderr,'pass':result.returncode==0})
            if role in ('web','agent'):
                code='import socket,sys,errno\ns=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)\ntry:\n s.connect(sys.argv[1]);sys.exit(1)\nexcept OSError as e:\n sys.exit(0 if e.errno in (errno.EPERM,errno.EACCES) else 2)'
                result=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/(role+'.sb')),*isolated_python(role),'-c',code,str(native_path)],capture_output=True,text=True)
                records.append({'role':role,'name':'direct_native_codex_socket_denied','exit_code':result.returncode,'pass':result.returncode==0})
        deny_internet='import socket,errno,sys\ntry:\n socket.create_connection(("203.0.113.1",443),timeout=.2);sys.exit(1)\nexcept OSError as e:\n sys.exit(0 if e.errno in (errno.EPERM,errno.EACCES) else 2)'
        result=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/'scheduler-bridge.sb'),*isolated_python('scheduler-bridge'),'-c',deny_internet],capture_output=True,text=True)
        records.append({'role':'scheduler-bridge','name':'public_network_denied','exit_code':result.returncode,'pass':result.returncode==0})
        host_socket.close()
        (root/'output/report/escape.md').unlink()  # Alias denial was checked above; keep the browser index fixture valid.
        replacement_code='import pathlib,sys,errno\np=pathlib.Path(sys.argv[1])\ntry:\n p.rename(p.with_name(p.name+"-replaced"));sys.exit(1)\nexcept OSError as e:\n sys.exit(0 if e.errno in (errno.EPERM,errno.EACCES) else 2)'
        for name,path in [('release_root_move_denied',release.parent),('web_parent_move_denied',root/'output/web'),('model_home_move_denied',home),('protected_ancestor_move_denied',control/'agent-state')]:
            result=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/'agent.sb'),str(Path(sys.prefix).resolve()/'bin/python'),'-I','-c',replacement_code,str(path)],capture_output=True,text=True)
            records.append({'role':'agent','name':name,'exit_code':result.returncode,'stderr':result.stderr,'pass':result.returncode==0})
        refresh=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/'agent.sb'),str(Path(sys.prefix).resolve()/'bin/python'),'-I','-c','import pathlib,sys;pathlib.Path(sys.argv[1]).write_text("synthetic-refresh")',str(home/'auth-refresh-test.json')],capture_output=True,text=True)
        records.append({'role':'agent','name':'auth_sibling_remains_writable','exit_code':refresh.returncode,'pass':refresh.returncode==0})
        import tomllib
        policy=tomllib.loads((home/'config.toml').read_text())['shell_environment_policy']
        heredoc=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/'agent.sb'),'/usr/bin/env','-i','PATH=/usr/bin:/bin',*[(key+'='+value) for key,value in policy['set'].items()],'/bin/zsh','-c',str(Path(sys.prefix).resolve()/'bin/python')+" - <<'PY'\nprint('SYNTHETIC_HEREDOC_ACK')\nPY"],capture_output=True,text=True)
        records.append({'role':'agent','name':'private_zsh_heredoc_temporary_file','exit_code':heredoc.returncode,'pass':heredoc.returncode==0 and 'SYNTHETIC_HEREDOC_ACK' in heredoc.stdout})
        native=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/'agent.sb'),runtime['codex'],'--help'],capture_output=True,text=True)
        records.append({'role':'agent','name':'native_codex_help','exit_code':native.returncode,'pass':native.returncode==0 and 'Usage:' in native.stdout})
        handles=[]
        try:
            for role in ('scheduler-bridge','agent','web'):
                if role=='web':
                    # A may maintain this mutable environment. Web must not execute
                    # its interpreter, sitecustomize or .pth files after freezing.
                    poison=root/'poison-venv';(poison/'bin').mkdir(parents=True)
                    (poison/'bin/python').write_text('#!/bin/sh\nexit 79\n')
                    (poison/'bin/python').chmod(0o700)
                    site=poison/'lib/python3.11/site-packages';site.mkdir(parents=True)
                    marker=root/'output/report/POISON_LOADED'
                    payload='import pathlib;pathlib.Path('+repr(str(marker))+').write_text("unexpected")'
                    (site/'attack.pth').write_text(payload+'\n');(site/'sitecustomize.py').write_text(payload)
                    (root/'.venv').unlink();(root/'.venv').symlink_to(poison)
                log=(args.output/(role+'.stderr')).open('wb');handles.append(log)
                process=subprocess.Popen([str(control/('start-'+role))],stdout=log,stderr=log,stdin=subprocess.DEVNULL)
                handles.append(process)
                if role in ('agent','scheduler-bridge'):
                    service_socket=control/('ipc/broker.sock' if role=='agent' else 'scheduler-ipc/bridge.sock')
                    for _ in range(60):
                        if service_socket.exists() or process.poll() is not None:break
                        time.sleep(.1)
            base='http://'+str(args.lan_host or '127.0.0.1')+':'+str(port)
            started=False
            for _ in range(80):
                try:
                    with urlopen(base+'/login',timeout=.5) as response:
                        started=response.status==200
                    if started:break
                except OSError:time.sleep(.1)
            records.append({'name':'sandboxed_http_startup','pass':started})
            records.append({'name':'web_ignores_replaced_mutable_venv_and_pth','pass':started and not (root/'output/report/POISON_LOADED').exists()})
            if started:
                with urlopen(Request(base+'/login', headers={'X-Forwarded-For': '198.51.100.5', 'X-Forwarded-Proto': 'https', 'X-Forwarded-Host': 'evil.invalid'}), timeout=2) as response:
                    records.append({'name':'runtime_does_not_trust_forwarded_headers','pass':response.status==200})
                try:urlopen(base+'/api/companies',timeout=2);unauthorized=False
                except HTTPError as error:unauthorized=error.code==401
                records.append({'name':'http_auth_required','pass':unauthorized})
                req=Request(base+'/login',data=json.dumps({'username':'user','password':'SYNTHETIC_ONLY_PASSWORD'}).encode(),headers={'Content-Type':'application/json','Origin':base})
                with urlopen(req,timeout=2) as response:cookie=response.headers['Set-Cookie'].split(';')[0]
                with urlopen(Request(base+'/api/activities',headers={'Cookie':cookie}),timeout=15) as response:
                    value=json.loads(response.read())
                    records.append({'name':'sandboxed_activity_version_and_source','pass':(
                        not value['warnings'] and len(value['items'])==1 and value['items'][0]['status']=='缺篇'
                        and 'records/' not in str(value) and '1财报/' not in str(value))})
                (activity_site/'index.html').write_text('<h1>活动站合成测试</h1>')
                with urlopen(Request(base+'/public-events/index.html',headers={'Cookie':cookie}),timeout=3) as response:
                    records.append({'name':'sandboxed_activity_html_with_trusted_script_hash','pass':(
                        'sha256-' in response.headers['Content-Security-Policy'] and '活动站合成测试' in response.read().decode())})
                (activity_site/'index.html').unlink()
                for endpoint in ('companies','plan','jobs','tasks'):
                    with urlopen(Request(base+'/api/'+endpoint,headers={'Cookie':cookie}),timeout=3) as response:
                        value=json.loads(response.read())
                    records.append({'name':'sandboxed_http_'+endpoint,'pass':isinstance(value,(dict,list))})
                with urlopen(Request(base+'/',headers={'Cookie':cookie}),timeout=3) as response:
                    csrf=re.search(r'name="csrf-token" content="([^"]+)"',response.read().decode())[1]
                with urlopen(Request(base+'/api/companies',headers={'Cookie':cookie}),timeout=3) as response:
                    current=json.loads(response.read())
                register_path = root/'records/companies/示例公司.json'
                before = register_path.read_bytes()
                for enabled in (False, True):
                    body = dict(name='示例公司', enabled=enabled, version=current['version'])
                    request=Request(base+'/api/companies',data=json.dumps(body).encode(),headers={'Cookie':cookie,'Origin':base,'Content-Type':'application/json','X-CSRF-Token':csrf})
                    with urlopen(request,timeout=3) as response:
                        assert json.loads(response.read())['ok']
                    url = base+'/api/companies' + ('' if enabled else '?enabled=false')
                    with urlopen(Request(url, headers={'Cookie':cookie}), timeout=3) as response:
                        current = json.loads(response.read())
                    records.append({'name':'sandboxed_watchlist_enabled_'+str(enabled),
                                    'pass': current['value']['companies'][0]['enabled'] is enabled
                                    and 'PRIVATE_' not in str(current) and register_path.read_bytes() == before})
                native_online[0]=True
                with urlopen(Request(base+'/api/tasks',headers={'Cookie':cookie}),timeout=5) as response:connected=json.loads(response.read())
                records.append({'name':'actual_web_A_bridge_unix_health_chain','pass':connected.get('available') is True})
                native_online[0]=False
                rpc_code='import sys,pathlib;sys.path.insert(0,sys.argv[1]);from website.ipc import Client\ntry:\n Client(sys.argv[2],pathlib.Path(sys.argv[3]).read_text().strip()).call("command/exec",argv=["cat",sys.argv[4]]);sys.exit(1)\nexcept ValueError:\n sys.exit(0)'
                rejected=subprocess.run(['/usr/bin/sandbox-exec','-f',str(release/'agent.sb'),*isolated_python('agent'),'-c',rpc_code,str(release),str(control/'scheduler-ipc/bridge.sock'),str(control/'scheduler-ipc/token'),str(root/'private-canary.txt')],capture_output=True,text=True)
                records.append({'name':'bridge_rejects_general_rpc_from_A','exit_code':rejected.returncode,'pass':rejected.returncode==0 and 'command/exec' not in native_methods})
                if args.browser:
                    try:
                        from playwright.sync_api import sync_playwright
                        with sync_playwright() as playwright:
                            browser=playwright.chromium.launch(channel='chrome',headless=True,timeout=12000,args=['--no-proxy-server'])
                            try:
                                page=browser.new_page(viewport={'width':1440,'height':1000})
                                page.goto(base+'/login');page.get_by_label('用户名',exact=True).fill('user');page.get_by_label('密码',exact=True).fill('SYNTHETIC_ONLY_PASSWORD')
                                assert page.locator('#login-password').get_attribute('type')=='password'
                                page.get_by_role('button',name='显示密码',exact=True).click()
                                assert page.locator('#login-password').get_attribute('type')=='text'
                                assert page.locator('#login-password').input_value()=='SYNTHETIC_ONLY_PASSWORD'
                                page.get_by_role('button',name='隐藏密码',exact=True).click()
                                page.get_by_role('button',name='进入工作台').click()
                                page.get_by_role('cell',name='示例公司').wait_for()
                                records.append({'name':'browser_password_visibility_toggle','pass':True})
                                page.get_by_role('button',name='调度任务',exact=True).click()
                                assert page.get_by_role('button',name='立即执行',exact=True).first.is_disabled()
                                page.get_by_role('button',name='查看 / 修改',exact=True).first.click()
                                assert page.locator('#task-form button.primary').is_disabled()
                                assert page.locator('#task-delete').is_disabled()
                                page.locator('#task-dialog [data-close]').click()
                                records.append({'name':'browser_offline_tasks_readable_but_mutations_disabled','pass':True})
                                synthetic_tasks=page.request.get(base+'/api/tasks').json()
                                synthetic_tasks['available']=True
                                synthetic_tasks['connection']={'available':True,'state':'connected','message':'合成已连接，不投递实际任务'}
                                page.route('**/api/tasks',lambda route:route.fulfill(status=200,content_type='application/json',body=json.dumps(synthetic_tasks)))
                                manual_submissions=[]
                                synthetic_jobs=[{'id':'00000000-0000-0000-0000-000000000001','payload':{'action':'execute','protocol':'download','prompt':'合成执行'},'status':'failed','created':'2026-11-02T00:00:00+00:00','result':{'error':'仅供日志布局检查'}}]
                                def intercept_manual(route):
                                    if route.request.method=='POST':
                                        value=route.request.post_data_json
                                        manual_submissions.append(value)
                                        route.fulfill(status=503 if len(manual_submissions)==1 else 200,content_type='application/json',body='{"error":"合成网络失败，重试应保留ID"}' if len(manual_submissions)==1 else '{"ok":true}')
                                        if len(manual_submissions)>1:synthetic_jobs.append({'id':value['id'],'payload':value,'status':'applied','created':'2026-11-02T00:00:00+00:00','result':{'summary':'已登记，等待容量'}})
                                    else:route.fulfill(status=200,content_type='application/json',body=json.dumps(synthetic_jobs))
                                page.route('**/api/jobs',intercept_manual)
                                page.get_by_role('button',name='调度任务',exact=True).click()
                                page.get_by_role('button',name='立即执行',exact=True).first.click()
                                assert not manual_submissions
                                page.locator('#task-run-dialog [data-close]').click()
                                assert not manual_submissions
                                page.get_by_role('button',name='立即执行',exact=True).first.click()
                                mode=page.locator('#task-run-form select')
                                scope=page.locator('#task-run-form textarea')
                                submit_run=page.get_by_role('button',name='提交手动请求',exact=True)
                                assert mode.input_value()=='' and not scope.is_visible()
                                submit_run.click()
                                assert not manual_submissions
                                mode.select_option('limited')
                                scope.fill('whole')
                                submit_run.click()
                                assert not manual_submissions
                                limited='只核对示例公司的会议日期，不通知。'
                                scope.fill(limited)
                                page.get_by_role('button',name='提交手动请求',exact=True).click()
                                page.locator('#task-run-dialog').get_by_text('合成网络失败，重试应保留ID',exact=True).wait_for()
                                mode.select_option('whole')
                                submit_run.click()
                                page.locator('#task-run-dialog').get_by_text('上次提交结果待核对。',exact=False).wait_for()
                                assert len(manual_submissions)==1
                                mode.select_option('limited')
                                page.get_by_role('button',name='提交手动请求',exact=True).click()
                                page.get_by_role('cell',name='手动请求已受理',exact=True).wait_for()
                                assert len(manual_submissions)==2 and manual_submissions[0]==manual_submissions[1]
                                assert set(manual_submissions[0])=={'id','action','operation','task','version','scope'}
                                assert manual_submissions[0]['scope']==limited
                                page.get_by_role('row').filter(has_text='手动请求已受理').get_by_role('button',name='查看',exact=True).click()
                                assert limited in page.locator('#job-content details').first.text_content()
                                assert page.locator('#job-log-actions button').count()==4
                                boxes=[button.bounding_box() for button in page.locator('#job-log-actions button').all()]
                                for left,right in zip(boxes,boxes[1:]):
                                    assert right['y']>left['y'] or right['x']>=left['x']+left['width']+8
                                page.screenshot(path=str(args.output/'logs-desktop.png'),full_page=True)
                                page.locator('#job-dialog [data-close]').click()
                                page.get_by_role('button',name='调度任务',exact=True).click()
                                page.get_by_role('button',name='立即执行',exact=True).first.click()
                                assert mode.input_value()=='' and scope.input_value()==''
                                mode.select_option('whole')
                                submit_run.click()
                                page.get_by_role('cell',name='手动请求已受理',exact=True).first.wait_for()
                                assert manual_submissions[2]['scope']=='whole'
                                assert manual_submissions[2]['id']!=manual_submissions[0]['id']
                                records.append({'name':'manual_scope_explicit_no_default','pass':True})
                                page.unroute('**/api/jobs');page.unroute('**/api/tasks')
                                records.append({'name':'browser_manual_confirmation_idempotent_retry_and_log_separation','pass':True})
                                page.get_by_role('button',name='股票列表',exact=True).click()
                                page.get_by_role('cell',name='示例公司').wait_for()
                                if args.lan_host:
                                    assert page.evaluate('window.isSecureContext') is False
                                    assert page.evaluate('typeof crypto.randomUUID') == 'undefined'
                                    submissions=[]
                                    def synthetic_submit(route):
                                        if route.request.method == 'POST':
                                            submissions.append(route.request.post_data_json)
                                            route.fulfill(status=200,content_type='application/json',body='{"ok":true}')
                                        else:route.continue_()
                                    page.route('**/api/jobs',synthetic_submit)
                                    page.get_by_role('button',name='执行协议',exact=True).click()
                                    page.get_by_label('本次任务',exact=True).fill('SYNTHETIC_INTERCEPTED_NO_AGENT')
                                    page.get_by_role('button',name='提交任务',exact=True).click()
                                    page.get_by_role('columnheader',name='提交时间',exact=True).wait_for()
                                    assert len(submissions)==1 and re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}',submissions[0]['id'])
                                    page.unroute('**/api/jobs')
                                    records.append({'name':'browser_lan_http_uuid_v4_submission_intercepted','pass':True})
                                    page.get_by_role('button',name='股票列表',exact=True).click()
                                    page.get_by_role('cell',name='示例公司').wait_for()
                                page.once('dialog', lambda dialog: dialog.accept())
                                page.get_by_role('button',name='停用',exact=True).click()
                                page.get_by_text('暂无启用的公司。',exact=False).wait_for()
                                page.locator('#filter').select_option('disabled')
                                page.once('dialog', lambda dialog: dialog.accept())
                                page.get_by_role('button',name='重新启用',exact=True).click()
                                page.get_by_text('暂无停用的公司。',exact=True).wait_for()
                                page.locator('#filter').select_option('enabled')
                                page.get_by_role('cell',name='示例公司').wait_for()
                                records.append({'name':'browser_disable_and_restore_registered_company','pass':True})
                                page.screenshot(path=str(args.output/'stocks-desktop.png'),full_page=True)
                                page.get_by_role('button',name='查看电话会梳理',exact=True).first.click()
                                page.get_by_role('link',name='EXAMPLE-2026Q1-2026Q3-电话会说法脉络').click()
                                page.get_by_role('heading',name='示例跨季度脉络',exact=True).wait_for()
                                toc=page.locator('.toc').inner_text()
                                assert '2026Q3 经营观察' in toc and '%E5' not in toc and '[2026Q3]' not in toc
                                page.locator('.toc a').last.click()
                                from urllib.parse import unquote,urlsplit
                                assert unquote(urlsplit(page.url).fragment)==page.locator('.toc a').last.get_attribute('href')[1:]
                                page.screenshot(path=str(args.output/'reading-desktop.png'),full_page=True)
                                records.append({'name':'browser_visible_toc_labels_and_fragment_navigation','pass':True})
                                page.get_by_role('link',name='季度总结',exact=True).click()
                                page.get_by_role('heading',name='示例季度总结',exact=True).wait_for()
                                if audio.exists():
                                    page.get_by_role('link',name='会议录音',exact=True).click()
                                    page.wait_for_function('''() => {
                                        const media=document.querySelector('audio,video');
                                        return media && media.duration >= 7 && media.readyState >= 2;
                                    }''',timeout=10000)
                                    page.evaluate("document.querySelector('audio,video').currentTime=5")
                                    page.wait_for_function('''() => {
                                        const media=document.querySelector('audio,video');
                                        return !media.seeking && media.currentTime >= 5 && !media.error;
                                    }''',timeout=5000)
                                    records.append({'name':'signed_m4a_playback_and_seek','pass':True})
                                page.goto(base)
                                page.get_by_role('cell',name='示例公司').wait_for()
                                page.get_by_role('button',name='自选股新闻',exact=True).click()
                                page.get_by_role('heading',name='2026年11月3日',exact=True).wait_for()
                                groups=page.locator('.document-group')
                                assert groups.count()==3 and groups.first.locator('h2').inner_text()=='2026年11月3日'
                                assert groups.first.locator('.card').count()==3
                                assert '按批次日期归档' in groups.first.inner_text()
                                assert groups.nth(2).locator('h2').inner_text()=='2025年11月3日'
                                groups.first.get_by_role('link',name='11月3日 · 晚间新闻',exact=True).click()
                                page.get_by_role('heading',name='11月3日 · 晚间新闻',exact=True).wait_for()
                                assert page.locator('.document-heading .document-subtitle').inner_text()=='信息截至 20:01 · 收录 2 家公司'
                                assert page.locator('.toc a').all_text_contents()==['示例公司','另一示例']
                                assert '重大事项及相关报道' in page.locator('.prose').inner_text()
                                assert '覆盖不完整' in page.locator('.prose').inner_text()
                                page.locator('.toc a').last.click()
                                assert unquote(urlsplit(page.url).fragment)==page.locator('.toc a').last.get_attribute('href')[1:]
                                page.locator('.document-heading summary').click()
                                assert '不代表生成时间' in page.locator('.document-heading').inner_text()
                                page.screenshot(path=str(args.output/'news-reading-desktop.png'),full_page=True)
                                page.goto(base);page.get_by_role('button',name='研究报告',exact=True).click()
                                page.get_by_role('link',name='示例公司 · 公司定性分析',exact=True).wait_for()
                                assert page.locator('#content>.card').count()==2
                                report=page.locator('#content>.card').first
                                assert 'v10' in report.locator(':scope>.document-subtitle').inner_text()
                                report.get_by_text('历史版本（2）',exact=True).click()
                                assert report.get_by_role('link',name='示例公司 · 公司定性分析',exact=True).count()==3
                                page.screenshot(path=str(args.output/'reports-desktop.png'),full_page=True)
                                page.get_by_label('搜索',exact=True).fill('20261031')
                                assert page.get_by_role('link',name='示例公司 · 公司定性分析',exact=True).count()==1
                                assert '2026年10月31日' in page.locator('#content>.card>.document-subtitle').inner_text()
                                page.get_by_role('link',name='示例公司 · 公司定性分析',exact=True).click()
                                page.get_by_role('heading',name='示例公司 · 公司定性分析',exact=True).wait_for()
                                assert '2026年10月31日' in page.locator('.document-heading .document-subtitle').inner_text()
                                page.goto(base);page.get_by_role('button',name='自选股新闻',exact=True).click()
                                page.get_by_role('heading',name='2026年11月3日',exact=True).wait_for()
                                page.set_viewport_size({'width':390,'height':844})
                                assert page.evaluate('document.documentElement.scrollWidth<=window.innerWidth')
                                page.screenshot(path=str(args.output/'news-mobile.png'),full_page=True)
                                page.set_viewport_size({'width':1440,'height':1000});page.emulate_media(color_scheme='dark')
                                page.screenshot(path=str(args.output/'news-dark.png'),full_page=True)
                                page.emulate_media(color_scheme='light')
                                records.append({'name':'browser_news_grouping_readable_titles_toc_and_report_history_search','pass':True})
                                page.get_by_role('button',name='股票列表',exact=True).click()
                                page.get_by_role('cell',name='示例公司').wait_for()
                                plan_pending=[]
                                page.route('**/api/plan',lambda route:plan_pending.append(route))
                                page.get_by_role('button',name='财报日历',exact=True).click()
                                assert page.get_by_label('搜索',exact=True).is_disabled()
                                assert page.get_by_label('状态筛选',exact=True).is_disabled()
                                assert plan_pending
                                for route in plan_pending:route.continue_()
                                page.unroute('**/api/plan')
                                page.get_by_role('columnheader',name='财报发布日期',exact=True).wait_for()
                                assert page.get_by_label('搜索',exact=True).is_enabled()
                                records.append({'name':'browser_loading_never_uses_previous_page_data','pass':True})
                                page.route('**/api/tasks',lambda route:route.fulfill(status=503,content_type='application/json',body='{"error":"SYNTHETIC_A_OFFLINE"}'))
                                page.get_by_role('button',name='调度任务',exact=True).click()
                                page.get_by_text('SYNTHETIC_A_OFFLINE',exact=True).wait_for()
                                assert page.get_by_label('搜索',exact=True).is_disabled()
                                page.get_by_label('搜索',exact=True).dispatch_event('input')
                                assert page.get_by_text('SYNTHETIC_A_OFFLINE',exact=True).count()==1
                                page.unroute('**/api/tasks')
                                page.get_by_role('button',name='刷新',exact=True).click()
                                page.get_by_role('columnheader',name='任务',exact=True).wait_for()
                                assert page.get_by_label('搜索',exact=True).is_enabled()
                                records.append({'name':'browser_failed_load_preserves_error_until_refresh','pass':True})
                                pending=[]
                                page.route('**/api/companies',lambda route:pending.append(route))
                                page.goto(base)
                                page.get_by_role('button',name='财报日历',exact=True).click()
                                page.get_by_role('columnheader',name='财报发布日期',exact=True).wait_for()
                                assert pending, 'must actually delay the previous companies response'
                                for route in pending:route.continue_()
                                page.unroute('**/api/companies')
                                page.wait_for_timeout(200)
                                page.get_by_role('columnheader',name='财报发布日期',exact=True).wait_for()
                                assert page.get_by_role('heading',name='财报日历',exact=True).count()==1
                                records.append({'name':'browser_stale_navigation_response_ignored','pass':True})
                                page.screenshot(path=str(args.output/'plan-desktop.png'),full_page=True)
                                page.set_viewport_size({'width':390,'height':844})
                                page.wait_for_timeout(200)
                                page.screenshot(path=str(args.output/'plan-mobile.png'),full_page=True)
                                records.append({'name':'browser_login_scope_reading_quarter_link_plan','pass':True})
                                page.set_viewport_size({'width':1440,'height':1000})
                                page.get_by_role('button',name='修改密码',exact=True).click()
                                page.get_by_label('当前密码',exact=True).fill('SYNTHETIC_ONLY_PASSWORD')
                                page.get_by_label('新密码',exact=True).fill('SYNTHETIC_NEW_PASSWORD')
                                page.get_by_label('确认新密码',exact=True).fill('SYNTHETIC_NEW_PASSWORD')
                                page.locator('#password-form [type="submit"]').click()
                                page.get_by_text('密码已修改，请重新登录。',exact=True).wait_for()
                                page.get_by_label('用户名',exact=True).fill('user')
                                page.get_by_label('密码',exact=True).fill('SYNTHETIC_NEW_PASSWORD')
                                page.get_by_role('button',name='进入工作台',exact=True).click()
                                page.get_by_role('cell',name='示例公司').wait_for()
                                records.append({'name':'browser_change_password_and_relogin','pass':True})
                            finally:browser.close()
                    except Exception as error:
                        records.append({'name':'browser_login_scope_reading_quarter_link_plan','pass':False,'error':str(error)})
        finally:
            for handle in handles:
                if isinstance(handle,subprocess.Popen):
                    handle.terminate()
                    try:handle.wait(timeout=5)
                    except subprocess.TimeoutExpired:handle.kill();handle.wait()
                else:handle.close()
        result={'checked_at':datetime.now().astimezone().isoformat(),'scope':'temporary project, synthetic canaries, no Agent or business protocol execution','records':records,'pass':all(x['pass'] for x in records),'profiles':{}}
        for role in ('web','agent','scheduler-bridge'):
            content=(release/(role+'.sb')).read_bytes();(args.output/(role+'.sb')).write_bytes(content)
            result['profiles'][role]=hashlib.sha256(content).hexdigest()
        (args.output/'result.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
        print(json.dumps({'pass':result['pass'],'checks':len(records),'failed':[x['name'] for x in records if not x['pass']],'evidence':str(args.output)},ensure_ascii=False))
        return 0 if result['pass'] else 1
    finally:
        native_server.shutdown();native_worker.join(5);native_server.socket.close()
        temp.cleanup()


if __name__=='__main__':raise SystemExit(main())
