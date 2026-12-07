import tempfile, shutil, subprocess, os, time, requests, uuid
from pathlib import Path
root=Path(__file__).parent
with tempfile.TemporaryDirectory() as tmp:
    dst=Path(tmp); shutil.copy(root/'server.py',dst); shutil.copytree(root/'static',dst/'static')
    env=dict(os.environ,BOSS_PORT='18765'); p=subprocess.Popen(['python',str(dst/'server.py')],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    try:
        s=requests.Session(); base='http://localhost:18765/api/'
        for i in range(50):
            try: s.get(base+'status',timeout=.5); break
            except requests.RequestException: time.sleep(.1)
        def post(path,data):
            r=s.post(base+path,json=data,timeout=3); assert r.ok,(path,r.text); return r.json()
        def state(): return s.get(base+'state',timeout=3).json()
        assert s.get(base+'state').status_code==401
        post('setup',{'password':'test-password-123'}); post('login',{'password':'test-password-123'})
        post('morning',{'op_id':str(uuid.uuid4()),'wake':'09:30'})
        operation=str(uuid.uuid4()); task={'op_id':operation,'title':'测试专注任务','category':'产品','minutes':25,'description':'完成验证'}
        post('task',task); assert post('task',task)['duplicate']; assert len(state()['tasks'])==1
        tid=state()['tasks'][0]['id']
        def act(a,**kw): return post('action',dict(id=tid,action=a,op_id=str(uuid.uuid4()),**kw))
        act('start'); t=state()['tasks'][0]; assert t['running_since'] and t['status']=='running'
        time.sleep(2); t2=state()['tasks'][0]; assert t2['running_since']==t['running_since']
        act('pause'); t=state()['tasks'][0]; assert t['focused']>=1 and t['running_since'] is None
        act('start'); act('done',detail='测试成果'); t=state()['tasks'][0]; assert t['status']=='done' and t['evidence']=='测试成果'
        before=t['focused']; act('done'); assert state()['tasks'][0]['focused']==before
        post('settings',{'timezone':'UTC'}); assert state()['timezone']=='UTC'; post('settings',{'timezone':'Asia/Shanghai'})
        assert '测试专注任务' in post('report',{'kind':'daily'})['content']
        assert '周报' in post('report',{'kind':'weekly'})['content']
        assert '没有发送真实邮件' in post('simulate',{'kind':'daily'})['message']
        data=s.get(base+'export').json(); assert len(data['tasks'])==1 and len(data['delivery'])==1
        print('PASS: authentication, wake, task idempotency, start, refresh state, pause, resume, completion, repeated completion, timezone UTC/Shanghai, daily/weekly reports, simulated mail, export')
    finally:
        p.terminate(); p.wait(timeout=5)
