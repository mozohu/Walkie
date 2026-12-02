"""推播通知（Web Push）端到端測試。另起測試用 agent-web（埠 3969、暫存目錄）＋假推播服務（https 127.0.0.1:3968、自簽憑證），
不碰正式服務、不連 Google／Apple 推播伺服器。假推播服務收到的內容用「瀏覽器那一端」的私鑰照 RFC 8291 解密、照 RFC 8292 驗 VAPID 簽章，
所以驗的是真的加密與簽章，不是自己跟自己比。
用法：cd ~ && NODE=<node 20+ 路徑> python3 -I ~/agent-web/test/push_test.py"""
import base64, hashlib, hmac, json, os, shutil, ssl, subprocess, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = os.environ.get('NODE', 'node'); PORT = 3969; PPORT = 3968; B = f'http://127.0.0.1:{PORT}'
T = tempfile.mkdtemp(prefix='aw-push-', dir=os.path.expanduser('~'))
SECRET = 'p' * 40; TOKEN = 'q' * 24; PUBLIC = 'https://agent-web.test/agent-web/'
ME, OTHER = 'me@example.com', 'b@example.com'
b64u = lambda b: base64.urlsafe_b64encode(b).rstrip(b'=').decode()
unb64u = lambda s: base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))

# ── 假推播服務：/ok/* 回 201 並記下內容，/gone 回 410 ──
subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-days', '1',
                '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1', '-keyout', f'{T}/k.pem', '-out', f'{T}/c.pem'],
               check=True, capture_output=True)
got = []
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        got.append({'path': self.path, 'headers': {k.lower(): v for k, v in self.headers.items()}, 'body': body})
        self.send_response(410 if self.path == '/gone' else 201); self.send_header('Content-Length', '0'); self.end_headers()
psrv = ThreadingHTTPServer(('127.0.0.1', PPORT), H)
ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); ctx.load_cert_chain(f'{T}/c.pem', f'{T}/k.pem')
psrv.socket = ctx.wrap_socket(psrv.socket, server_side=True)
threading.Thread(target=psrv.serve_forever, daemon=True).start()

# ── 測試實例 ──
FAKE = os.path.join(T, 'fake-agent.sh'); open(FAKE, 'w').write('#!/bin/sh\nsleep 2\n'); os.chmod(FAKE, 0o755)
os.makedirs(f'{T}/home-b')
json.dump([{'email': ME, 'home': os.path.expanduser('~'), 'agents': [{'id': 'pa-claude', 'name': '甲', 'provider': 'claude', 'bin': FAKE}]},
           {'email': OTHER, 'home': f'{T}/home-b', 'agents': [{'id': 'pb-claude', 'name': '乙', 'provider': 'claude', 'bin': FAKE}]}],
          open(f'{T}/users.json', 'w'), ensure_ascii=False)
[shutil.copy(os.path.join(SRC, f), T) for f in os.listdir(SRC) if f.endswith('.mjs')]; shutil.copytree(os.path.join(SRC, 'public'), os.path.join(T, 'public'))
env = {k: v for k, v in os.environ.items() if k not in ('ALLOWED_EMAILS', 'AGENTS_FILE')}
env.update(PORT=str(PORT), HOST='127.0.0.1', DATA_DIR=f'{T}/data', SPEAK_MODEL='off', USERS_FILE='users.json', ADMIN_EMAILS=ME, PUSH_ENDPOINT_HOSTS='127.0.0.1',
           GOOGLE_CLIENT_ID='test.apps.googleusercontent.com', SESSION_SECRET=SECRET, WEB_TOKEN=TOKEN, PUBLIC_URL=PUBLIC,
           NODE_EXTRA_CA_CERTS=f'{T}/c.pem')
srv = subprocess.Popen([NODE, 'server.mjs'], cwd=T, env=env, stdout=open(f'{T}/server.log', 'w'), stderr=subprocess.STDOUT)
res = []
def mark(ok, msg): res.append(bool(ok)); print('過  ' if ok else '不過', msg, flush=True)
def cookie(email):
    p = base64.urlsafe_b64encode(json.dumps({'e': email, 'x': int(time.time()) + 3600}).encode()).rstrip(b'=').decode()
    s = base64.urlsafe_b64encode(hmac.new(SECRET.encode(), p.encode(), hashlib.sha256).digest()).rstrip(b'=').decode()
    return f'agentweb={p}.{s}'
def req(path, who=None, body=None, extra=None):
    h = {'X-Agent-Web': '1', 'Content-Type': 'application/json', **(extra or {})}
    if who == 'bearer': h['Authorization'] = 'Bearer ' + TOKEN
    elif who: h['Cookie'] = cookie(who)
    r = urllib.request.Request(B + path, data=None if body is None else json.dumps(body).encode(), headers=h, method='GET' if body is None else 'POST')
    try:
        with urllib.request.urlopen(r, timeout=20) as x: return x.status, json.loads(x.read() or b'{}')
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read() or b'{}')

# 瀏覽器那一端的訂閱金鑰
ua_priv = ec.generate_private_key(ec.SECP256R1())
ua_pub = ua_priv.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
auth = os.urandom(16)
def sub(path): return {'endpoint': f'https://127.0.0.1:{PPORT}{path}', 'keys': {'p256dh': b64u(ua_pub), 'auth': b64u(auth)}}

def decrypt(body):
    salt, rs, idlen = body[:16], int.from_bytes(body[16:20], 'big'), body[20]
    as_pub = body[21:21 + idlen]; ct = body[21 + idlen:]
    secret = ua_priv.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = HKDF(hashes.SHA256(), 32, auth, b'WebPush: info\0' + ua_pub + as_pub).derive(secret)
    cek = HKDF(hashes.SHA256(), 16, salt, b'Content-Encoding: aes128gcm\0').derive(ikm)
    nonce = HKDF(hashes.SHA256(), 12, salt, b'Content-Encoding: nonce\0').derive(ikm)
    pt = AESGCM(cek).decrypt(nonce, ct, None)
    assert rs == 4096 and pt.endswith(b'\x02')
    return json.loads(pt[:-1])

def verify_vapid(authz, server_pub_b64):
    t = authz.split('t=')[1].split(',')[0].strip(); k = authz.split('k=')[1].strip()
    h, p, s = t.split('.')
    sig = unb64u(s); der = encode_dss_signature(int.from_bytes(sig[:32], 'big'), int.from_bytes(sig[32:], 'big'))
    pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(k))
    pub.verify(der, f'{h}.{p}'.encode(), ec.ECDSA(hashes.SHA256()))
    return k == server_pub_b64, json.loads(unb64u(h)), json.loads(unb64u(p))

try:
    for _ in range(50):
        try: urllib.request.urlopen(B + '/healthz', timeout=1); break
        except Exception: time.sleep(0.1)
    if srv.poll() is not None: raise SystemExit('測試用 agent-web 沒起來：\n' + open(f'{T}/server.log').read()[-1500:])

    code, d = req('/api/push', ME); server_key = d.get('publicKey', '')
    mark(code == 200 and len(unb64u(server_key)) == 65 and d['devices'] == 0, '取得伺服器公鑰（65 bytes）、還沒有裝置')
    st = os.stat(f'{T}/data/vapid.json'); mark(oct(st.st_mode)[-3:] == '600', 'vapid.json 權限 600')
    code, _ = req('/api/push/subscribe', ME, {'subscription': {**sub('/ok/1'), 'endpoint': 'http://127.0.0.1/x'}})
    mark(code == 400, '非 https 的訂閱網址拒收')
    code, _ = req('/api/push/subscribe', ME, {'subscription': {**sub('/ok/1'), 'keys': {'p256dh': 'abc', 'auth': 'x'}}})
    mark(code == 400, '金鑰格式不對拒收')
    code, d = req('/api/push/subscribe', ME, {'subscription': sub('/ok/1')})
    mark(code == 200 and d['devices'] == 1, '訂閱第一台裝置')
    code, d = req('/api/push/subscribe', ME, {'subscription': sub('/gone')})
    mark(code == 200 and d['devices'] == 2, '訂閱第二台（之後會回 410 失效）')
    code, d = req('/api/push/subscribe', OTHER, {'subscription': sub('/ok/other')})
    mark(code == 200 and d['devices'] == 1, '別的帳號訂閱自己的裝置')

    code, _ = req('/api/notify', ME, {'title': 'x'})
    mark(code == 403, '登入的使用者不能用 /api/notify 推給別人（只收本機服務）')
    code, _ = req('/api/notify', 'bearer', {'title': 'x'}, {'X-Real-IP': '1.2.3.4'})
    mark(code == 401, '經 nginx 進來的 Bearer 不收')

    # SSE：開著的畫面要即時收到
    sse = []
    def listen():
        r = urllib.request.Request(B + '/api/events?agent=pa-claude', headers={'Cookie': cookie(ME)})
        with urllib.request.urlopen(r, timeout=15) as x:
            for line in x:
                if line.startswith(b'data: '):
                    ev = json.loads(line[6:])
                    if ev.get('type') == 'notification': sse.append(ev['note']); return
    th = threading.Thread(target=listen, daemon=True); th.start(); time.sleep(0.8)

    long_body = '語音轉文字週報\n' + '錯字率 12% → 8%。' * 60
    got.clear()
    code, d = req('/api/notify', 'bearer', {'title': '🎤 語音轉文字週報', 'body': long_body, 'tag': 'stt-weekly', 'source': 'weekly-report'})
    mark(code == 200 and d.get('devices') == 2 and d.get('sent') == 1 and d.get('failed') == 1 and d.get('removed') == 1,
         f'推給預設收件人（管理員）兩台：一台送達、410 那台失敗並移除（{d}）')
    ok_req = next((g for g in got if g['path'] == '/ok/1'), None)
    mark(ok_req and not any(g['path'] == '/ok/other' for g in got), '只推給收件帳號的裝置，別的帳號收不到')
    h = ok_req['headers'] if ok_req else {}
    mark(h.get('content-encoding') == 'aes128gcm' and h.get('ttl') == '86400' and h.get('topic') == 'stt-weekly', f'標頭：aes128gcm、TTL、Topic（{ {k: h.get(k) for k in ("content-encoding", "ttl", "topic", "urgency")} }）')
    try:
        same_key, head, claims = verify_vapid(h.get('authorization', ''), server_key)
        mark(same_key and head == {'typ': 'JWT', 'alg': 'ES256'} and claims['aud'] == f'https://127.0.0.1:{PPORT}' and claims['sub'] == PUBLIC and claims['exp'] > time.time(),
             f'VAPID 簽章用伺服器公鑰驗得過；aud＝推播服務、sub＝PUBLIC_URL（{claims}）')
    except Exception as e: mark(False, f'VAPID 驗證失敗 {e!r}')
    try:
        payload = decrypt(ok_req['body'])
        mark(payload['title'] == '🎤 語音轉文字週報' and payload['body'].endswith('…') and len(payload['body']) <= 400 and payload['tag'] == 'stt-weekly' and payload['id'] == d['id'],
             '用瀏覽器端私鑰照 RFC 8291 解得開；推播只帶 400 字摘要')
    except Exception as e: mark(False, f'解密失敗 {e!r}')

    th.join(5)
    mark(sse and sse[0]['title'] == '🎤 語音轉文字週報' and sse[0]['body'] == long_body, '開著的畫面經 SSE 即時收到全文')
    code, d2 = req('/api/push', ME)
    mark(d2['devices'] == 1, '410 失效的裝置已自動刪掉')
    code, d3 = req('/api/notifications', ME); notes = d3.get('notes', [])
    mark(code == 200 and notes and notes[0]['body'] == long_body and notes[0]['source'] == 'weekly-report', '通知清單有全文')
    code, d4 = req('/api/notifications', OTHER)
    mark(code == 200 and d4['notes'] == [], '別的帳號看不到這則')

    got.clear()
    code, d5 = req('/api/notify', 'bearer', {'to': OTHER, 'title': '給乙', 'body': 'hi'})
    mark(code == 200 and d5['sent'] == 1 and [g['path'] for g in got] == ['/ok/other'], '指定收件人 to 只推給那個帳號')
    got.clear()
    code, d6 = req('/api/push/test', ME, {})
    mark(code == 200 and d6['sent'] == 1 and decrypt(got[0]['body'])['title'] == '測試通知', '「送一則測試」推給自己')
    code, d7 = req('/api/push/unsubscribe', ME, {'endpoint': sub('/ok/1')['endpoint']})
    mark(code == 200 and d7['removed'] == 1 and d7['devices'] == 0, '關閉這台的推播')
    code, d8 = req('/api/push/unsubscribe', ME, {'endpoint': sub('/ok/other')['endpoint']})
    mark(d8['removed'] == 0, '不能取消別人的訂閱')

    sw = urllib.request.urlopen(B + '/sw.js').read().decode()
    mark("addEventListener('push'" in sw and "addEventListener('notificationclick'" in sw and 'showNotification' in sw, 'service worker 有 push／notificationclick')
    page = urllib.request.urlopen(B + '/').read().decode()
    mark('id="notesDlg"' in page and 'data-act="notes"' in page, '畫面有「通知」選單與對話框')
finally:
    srv.terminate()
    try: srv.wait(10)
    except Exception: srv.kill()
    psrv.shutdown()
    shutil.rmtree(T, ignore_errors=True)
print(f'\n{sum(res)} 過／{len(res) - sum(res)} 不過')
raise SystemExit(0 if all(res) else 1)
