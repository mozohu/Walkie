"""agent-web PWA 驗收（筆電有 Playwright 的地方跑）：python3 test/pwatest.py https://walkie.example.com/ [SESSION_SECRET [登入帳號 email]]
不給 SESSION_SECRET 只跑不用登入的項目；帳號預設用 PWATEST_EMAIL 環境變數。installabilityErrors 為空才算過。"""
import sys, json, time, hmac, hashlib, base64
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
BASE = sys.argv[1].rstrip('/') + '/'
SECRET = sys.argv[2].encode() if len(sys.argv) > 2 else None
import os
EMAIL = sys.argv[3] if len(sys.argv) > 3 else os.environ.get('PWATEST_EMAIL', 'you@example.com')
host = urlparse(BASE).hostname; cpath = urlparse(BASE).path
def cookie():
    p = base64.urlsafe_b64encode(json.dumps({'e': EMAIL, 'x': int(time.time()) + 600}).encode()).rstrip(b'=')
    return (p + b'.' + base64.urlsafe_b64encode(hmac.new(SECRET, p, hashlib.sha256).digest()).rstrip(b'=')).decode()
res = []
def mark(ok, msg, extra=''): res.append(bool(ok)); print('過  ' if ok else '不過', msg, '' if ok else extra)
IOS_UA = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1'
LINE_UA = 'Mozilla/5.0 (Linux; Android 14; Pixel 7 Build/UQ1A; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/129.0 Mobile Safari/537.36 Line/14.15.1'
BLOCK_BIP = "window.addEventListener('beforeinstallprompt', e => e.stopImmediatePropagation(), true);"
FAKE_BIP = """setTimeout(() => { const e = new Event('beforeinstallprompt'); e.prompt = async () => { window.__prompted = true; };
  e.userChoice = Promise.resolve({ outcome: 'accepted' }); window.dispatchEvent(e); }, 300);"""
with sync_playwright() as p:
    b = p.chromium.launch()
    def ctx(**kw):
        c = b.new_context(viewport={'width': 390, 'height': 844}, device_scale_factor=3, is_mobile=True, has_touch=True, locale='zh-TW', **kw)
        if SECRET: c.add_cookies([{'name': 'agentweb', 'value': cookie(), 'domain': host, 'path': cpath, 'secure': BASE.startswith('https')}])
        return c
    # 1. 可安裝性（Chrome 的判定）＋ SW
    c = ctx(); pg = c.new_page(); errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
    pg.goto(BASE); pg.wait_for_timeout(3000)
    cdp = c.new_cdp_session(pg)
    ie = cdp.send('Page.getInstallabilityErrors')['installabilityErrors']
    mark(ie == [], 'Chrome 判定可安裝（installabilityErrors 為空）', ie)
    man = cdp.send('Page.getAppManifest'); data = json.loads(man.get('data') or '{}')
    mark(not man.get('errors'), 'manifest 可解析', man.get('errors'))
    mark(any(i.get('purpose') == 'maskable' for i in data.get('icons', [])), '有 maskable 圖示')
    mark(data.get('shortcuts'), '有「語音模式」捷徑')
    sw = pg.evaluate("navigator.serviceWorker.getRegistrations().then(rs => rs.map(r => ({scope: r.scope, active: !!r.active})))")
    mark(any(s['active'] for s in sw), 'service worker 已啟用', sw)
    mark(pg.evaluate("!!document.querySelector('link[rel=apple-touch-icon]')"), '有 apple-touch-icon')
    # SW 不可以攔 /api/：重新整理後 API 仍要回伺服器的即時結果
    st = pg.evaluate("fetch('api/agents').then(r => r.status)")
    mark(st == (200 if SECRET else 401), 'API 不經 SW 快取（狀態 %s）' % st)
    mark(not errs, '沒有 JS 錯誤', errs)
    c.close()
    # 2. Chrome 可安裝：有 beforeinstallprompt → 選單出現「安裝到主畫面」，按下去叫 prompt()
    c = ctx(); c.add_init_script(FAKE_BIP); pg = c.new_page(); pg.goto(BASE); pg.wait_for_timeout(1200)
    box = '#installMenu' if SECRET else '#installLogin'
    if SECRET: pg.click('#menuBtn')
    txt = pg.inner_text(box)
    mark('安裝到主畫面' in txt, 'Chrome：顯示「安裝到主畫面」', txt)
    pg.screenshot(path='/tmp/aw-pwa-s-menu-%s.png' % ('in' if SECRET else 'out'))
    pg.click(box + ' button'); pg.wait_for_timeout(300)
    mark(pg.evaluate('window.__prompted === true'), 'Chrome：按下去叫出安裝視窗')
    mark(pg.inner_text(box).strip() == '', 'Chrome：裝好後入口消失')
    c.close()
    # 3. LINE 內建瀏覽器 → 用 Chrome 開啟（真的 <a href=intent://>）
    c = ctx(user_agent=LINE_UA); pg = c.new_page(); pg.goto(BASE + '?openExternalBrowser=1'); pg.wait_for_timeout(800)
    href = pg.get_attribute('#installMenu a, #installLogin a', 'href') if pg.query_selector('#installMenu a, #installLogin a') else None
    mark(href and href.startswith('intent://') and 'package=com.android.chrome' in href, 'LINE：給 intent:// 連結改用 Chrome', href)
    c.close()
    # 4. iPhone Safari → 教「分享 → 加入主畫面」
    c = ctx(user_agent=IOS_UA); c.add_init_script(BLOCK_BIP); pg = c.new_page(); pg.goto(BASE); pg.wait_for_timeout(800)
    t = pg.inner_text('#installLogin') + pg.inner_text('#installMenu')
    mark('加入主畫面' in t, 'iPhone：顯示「分享 → 加入主畫面」說明', t)
    c.close()
    # 5. 語音捷徑 ?voice=1
    if SECRET:
        c = ctx(); pg = c.new_page(); pg.goto(BASE + '?voice=1'); pg.wait_for_timeout(1200)
        mark(not pg.evaluate("document.querySelector('#voice').hidden"), '捷徑 ?voice=1：直接開語音畫面')
        mark('點圓圈開始' in pg.inner_text('#vState'), '捷徑：提示點圓圈開始（瀏覽器要點一下才准出聲）')
        mark('voice' not in pg.url, '捷徑：網址參數清掉（重新整理不會再跳）', pg.url)
        pg.screenshot(path='/tmp/aw-pwa-s-voice-shortcut.png'); c.close()
    b.close()
print('%d 過／%d 不過' % (sum(res), len(res) - sum(res)))
