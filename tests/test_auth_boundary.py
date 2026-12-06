import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
MODULE = next(p for p in [ROOT/'app/auth_boundary.py', ROOT/'backend/auth_boundary.py', ROOT/'backend/app/auth_boundary.py', ROOT/'auth_boundary.py'] if p.exists())
spec = importlib.util.spec_from_file_location('gate', MODULE)
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)

IS_FLASK = (ROOT / 'auth_boundary.py').exists() or (ROOT / 'backend/auth_boundary.py').exists()

class SecurityTests(unittest.IsolatedAsyncioTestCase):
    async def invoke(self, name, path, headers=None, method='GET', kind='http'):
        messages=[]
        async def downstream(scope, receive, send):
            self.assertTrue(scope['state']['ktizo_authorized'])
            await send({'type': 'http.response.start', 'status': 204})
        async def receive():return {'type':'http.request','body':b''}
        async def send(message):messages.append(message)
        def verifier(cookie, app_id, requested_path, requested_method):
            self.assertEqual(name,app_id)
            return cookie=='session=valid'
        app=gate.SessionBoundary(downstream,name,verifier)
        await app({'type':kind,'path':path,'method':method,'headers':[(k.encode(),v.encode()) for k,v in (headers or {}).items()]},receive,send)
        return messages[0]

    @unittest.skipIf(IS_FLASK, 'ASGI adapter only')
    async def test_default_deny_http_websocket_and_cross_origin(self):
        for app in ['loomian','poetry','watchdog','gallery','redink','youtube']:
            for path in ['/','/api/private','/static/index.html']:
                self.assertEqual((await self.invoke(app,path))['status'],401)
                self.assertEqual((await self.invoke(app,path,{'cookie':'session=forged','x-auth-status':'authenticated'}))['status'],401)
                self.assertEqual((await self.invoke(app,path,{'cookie':'session=valid'}))['status'],204)
                self.assertEqual((await self.invoke(app,path,{'cookie':'session=valid','origin':'https://tensor.ktizo.io'}))['status'],401)
            self.assertEqual((await self.invoke(app,'/health'))['status'],204)
            self.assertEqual((await self.invoke(app,'/health',method='POST'))['status'],401)
            self.assertEqual((await self.invoke(app,'/ws',kind='websocket'))['code'],1008)
            self.assertEqual((await self.invoke(app,'/ws',{'cookie':'session=valid'},kind='websocket'))['status'],204)

    @unittest.skipIf(IS_FLASK, 'ASGI adapter only')
    async def test_service_keys_cannot_read_general_data_or_cross_sources(self):
        env={'LOOMIAN_THERAPY_API_KEY':'therapy-key','LOOMIAN_AUDAY_API_KEY':'auday-key','LOOMIAN_API_KEY':'ingest-key','POETRY_API_KEY':'camera-key'}
        with patch.dict(os.environ,env):
            self.assertEqual((await self.invoke('loomian','/api/sources/therapy/memories/1234',{'x-api-key':'therapy-key'},'PUT'))['status'],204)
            for key in ['therapy-key','auday-key','ingest-key']:
                self.assertEqual((await self.invoke('loomian','/api/web/records',{'x-api-key':key}))['status'],401)
            self.assertEqual((await self.invoke('loomian','/api/sources/auday/memories/1234',{'x-api-key':'therapy-key'},'PUT'))['status'],401)
            self.assertEqual((await self.invoke('poetry','/api/upload',{'x-api-key':'camera-key'},'POST'))['status'],204)
            self.assertEqual((await self.invoke('poetry','/api/poems',{'x-api-key':'camera-key'}))['status'],401)

    def test_auth_errors_and_redirect_fail_closed(self):
        import urllib.error
        for error in [TimeoutError(),urllib.error.HTTPError('http://auth',302,'redirect',{},None)]:
            with patch('urllib.request.OpenerDirector.open',side_effect=error):
                self.assertFalse(gate.verify_session('session=valid','loomian','/','GET'))

    @unittest.skipUnless(IS_FLASK, 'Flask adapter only')
    def test_flask_enforces_sessions_and_scoped_keys(self):
        from flask import Flask
        for name in ['poetry','redink']:
            app=Flask(name);gate.install_flask_boundary(app,name,lambda cookie,*a:cookie=='session=valid')
            app.add_url_rule('/api/private',view_func=lambda:'private')
            client=app.test_client()
            self.assertEqual(client.get('/api/private').status_code,401)
            client.set_cookie('session','valid')
            self.assertEqual(client.get('/api/private').status_code,200)
            self.assertEqual(client.get('/api/private',headers={'Origin':'https://tensor.ktizo.io'}).status_code,401)

if __name__=='__main__':unittest.main()
