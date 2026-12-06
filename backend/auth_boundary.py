"""Default-deny application boundary for browser sessions and scoped integrations."""
import asyncio
import hmac
import os
import re
import urllib.error
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def verify_session(cookie, app_id, path, method):
    if not cookie:
        return False
    request = urllib.request.Request('http://auth:3000/auth/verify', headers={
        'Cookie': cookie, 'X-Forwarded-Host': app_id + '.ktizo.io',
        'X-Forwarded-Proto': 'https', 'X-Forwarded-Uri': path,
        'X-Forwarded-Method': method})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=3) as response:
            return response.status == 200 and response.headers.get('X-Auth-Status') == 'authenticated'
    except (OSError, urllib.error.URLError, ValueError):
        return False

def service_allowed(app_id, path, method, key):
    roles = []
    if app_id == 'loomian':
        if re.fullmatch(r'/api/sources/therapy/memories/[0-9a-fA-F-]+(?:/restore)?', path):
            roles.append('LOOMIAN_THERAPY_API_KEY')
        if re.fullmatch(r'/api/sources/auday/(?:memories/[0-9a-fA-F-]+(?:/restore)?|policy)', path):
            roles.append('LOOMIAN_AUDAY_API_KEY')
        if path == '/api/sources/wake' and method == 'POST':
            roles.extend(['LOOMIAN_THERAPY_API_KEY', 'LOOMIAN_AUDAY_API_KEY'])
        if (path in ('/api/upload/voice', '/api/upload/screenshot') and method == 'POST') or (path == '/api/voice/transcript' and method == 'GET'):
            roles.append('LOOMIAN_API_KEY')
    if app_id == 'poetry' and method == 'POST' and path in ('/api/upload', '/api/camera/heartbeat'):
        roles.append('POETRY_API_KEY')
    return any(os.environ.get(role) and key and hmac.compare_digest(os.environ[role].encode(), key.encode()) for role in roles)

class SessionBoundary:
    def __init__(self, app, app_id, verifier=verify_session):
        self.app, self.app_id, self.verifier = app, app_id, verifier

    async def __call__(self, scope, receive, send):
        if scope['type'] not in ('http', 'websocket'):
            return await self.app(scope, receive, send)
        from starlette.datastructures import Headers
        from starlette.responses import JSONResponse
        headers = Headers(scope=scope)
        path, method = scope['path'], scope.get('method', 'GET')
        public = scope['type'] == 'http' and method in ('GET', 'HEAD') and path == '/health'
        # The signed Pub/Sub callback verifies its Google identity in the handler.
        callback = self.app_id == 'watchdog' and method == 'POST' and path == '/api/v1/nest/events'
        allowed = public or callback
        origin = headers.get('origin')
        if not allowed and (not origin or origin == 'https://' + self.app_id + '.ktizo.io'):
            allowed = service_allowed(self.app_id, path, method, headers.get('x-api-key', ''))
            if not allowed and headers.get('cookie'):
                allowed = await asyncio.to_thread(self.verifier, headers['cookie'], self.app_id, path, method)
        if allowed:
            scope.setdefault('state', {})['ktizo_authorized'] = True
            return await self.app(scope, receive, send)
        if scope['type'] == 'websocket':
            return await send({'type': 'websocket.close', 'code': 1008})
        await JSONResponse({'detail': 'Authentication required'}, status_code=401)(scope, receive, send)

def install_flask_boundary(app, app_id, verifier=verify_session):
    from flask import request, jsonify, g
    @app.before_request
    def require_identity():
        path, method = request.path, request.method
        public = path in ('/health', '/api/health') and method in ('GET', 'HEAD')
        origin = request.headers.get('Origin')
        allowed = public
        if not allowed and (not origin or origin == 'https://' + app_id + '.ktizo.io'):
            allowed = service_allowed(app_id, path, method, request.headers.get('X-API-Key', ''))
            if not allowed:
                allowed = verifier(request.headers.get('Cookie', ''), app_id, path, method)
        if not allowed:
            return jsonify(error='Authentication required'), 401
        g.ktizo_authorized = True
