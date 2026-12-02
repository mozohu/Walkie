// Web Push（伺服器推播到手機／電腦的通知）——無外部套件，只用 node:crypto。
//   VAPID（RFC 8292）：ES256 簽的 JWT，Authorization: vapid t=<jwt>, k=<公鑰>
//   內容加密（RFC 8291 aes128gcm）：ECDH(P-256) ＋ HKDF ＋ AES-128-GCM
// 資料：DATA_DIR/vapid.json（600，伺服器金鑰）、push-subs.json（訂閱）、notifications.jsonl（通知紀錄，畫面上看全文）
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';

const b64u = b => Buffer.from(b).toString('base64url');
const unb64u = s => Buffer.from(String(s), 'base64url');

// ── VAPID 金鑰（第一次用時產生，之後固定；換掉＝所有訂閱失效）──────────
export function loadVapid(dataDir) {
  const f = path.join(dataDir, 'vapid.json');
  try {
    const v = JSON.parse(fs.readFileSync(f, 'utf8'));
    if (v.publicKey && v.privateKey) return v;
  } catch {}
  const ecdh = crypto.createECDH('prime256v1');
  ecdh.generateKeys();
  const v = { publicKey: b64u(ecdh.getPublicKey()), privateKey: b64u(ecdh.getPrivateKey()), createdAt: new Date().toISOString() };
  fs.writeFileSync(f, JSON.stringify(v, null, 2), { mode: 0o600 });
  return v;
}

function vapidPrivateKeyObject(v) {
  const pub = unb64u(v.publicKey);
  return crypto.createPrivateKey({ format: 'jwk', key: { kty: 'EC', crv: 'P-256', d: v.privateKey, x: b64u(pub.subarray(1, 33)), y: b64u(pub.subarray(33, 65)) } });
}

/** VAPID Authorization 標頭。subject 要是 https: 或 mailto:（Apple 會拒 localhost） */
export function vapidAuth(endpoint, v, subject, ttlSec = 12 * 3600, nowSec = Math.floor(Date.now() / 1000)) {
  const aud = new URL(endpoint).origin;
  const head = b64u(JSON.stringify({ typ: 'JWT', alg: 'ES256' }));
  const body = b64u(JSON.stringify({ aud, exp: nowSec + ttlSec, sub: subject }));
  const sig = crypto.sign('sha256', Buffer.from(`${head}.${body}`), { key: vapidPrivateKeyObject(v), dsaEncoding: 'ieee-p1363' });
  return `vapid t=${head}.${body}.${b64u(sig)}, k=${v.publicKey}`;
}

// ── RFC 8291 加密 ─────────────────────────────────────
/** keys：訂閱的 { p256dh, auth }。test：{ asPrivate, salt } 固定隨機值（只給測試向量用） */
export function encrypt(plaintext, keys, test = {}) {
  const uaPublic = unb64u(keys.p256dh), authSecret = unb64u(keys.auth);
  if (uaPublic.length !== 65 || authSecret.length < 16) throw new Error('訂閱金鑰格式不對');
  const as = crypto.createECDH('prime256v1');
  if (test.asPrivate) as.setPrivateKey(unb64u(test.asPrivate)); else as.generateKeys();
  const asPublic = as.getPublicKey();
  const ecdhSecret = as.computeSecret(uaPublic);
  const salt = test.salt ? unb64u(test.salt) : crypto.randomBytes(16);
  const keyInfo = Buffer.concat([Buffer.from('WebPush: info\0'), uaPublic, asPublic]);
  const ikm = Buffer.from(crypto.hkdfSync('sha256', ecdhSecret, authSecret, keyInfo, 32));
  const cek = Buffer.from(crypto.hkdfSync('sha256', ikm, salt, Buffer.from('Content-Encoding: aes128gcm\0'), 16));
  const nonce = Buffer.from(crypto.hkdfSync('sha256', ikm, salt, Buffer.from('Content-Encoding: nonce\0'), 12));
  const rs = 4096;
  const data = Buffer.concat([Buffer.from(plaintext), Buffer.from([2])]);   // 0x02＝最後一筆記錄的分隔
  if (data.length + 16 > rs) throw new Error('通知內容太長');
  const c = crypto.createCipheriv('aes-128-gcm', cek, nonce);
  const ct = Buffer.concat([c.update(data), c.final(), c.getAuthTag()]);
  const header = Buffer.alloc(21);
  salt.copy(header, 0);
  header.writeUInt32BE(rs, 16);
  header[20] = asPublic.length;
  return Buffer.concat([header, asPublic, ct]);
}

/** 送一則。回 { ok, status, gone }；gone＝訂閱已失效（404／410）要刪 */
export async function sendPush(sub, payload, { vapid, subject, ttl = 86400, urgency = 'normal', topic } = {}) {
  const body = encrypt(JSON.stringify(payload), sub.keys);
  const headers = {
    'Content-Encoding': 'aes128gcm', 'Content-Type': 'application/octet-stream', TTL: String(ttl), Urgency: urgency,
    Authorization: vapidAuth(sub.endpoint, vapid, subject),
  };
  if (topic) headers.Topic = String(topic).replace(/[^A-Za-z0-9_-]/g, '').slice(0, 32);
  try {
    const r = await fetch(sub.endpoint, { method: 'POST', headers, body, signal: AbortSignal.timeout(15000) });
    const text = r.ok ? '' : (await r.text().catch(() => '')).slice(0, 200);
    return { ok: r.ok, status: r.status, gone: r.status === 404 || r.status === 410, error: text || undefined };
  } catch (e) { return { ok: false, status: 0, error: e.message }; }
}

// ── 訂閱與通知紀錄 ─────────────────────────────────────
export class PushStore {
  constructor(dataDir, { subject, log = () => {}, extraHosts = process.env.PUSH_ENDPOINT_HOSTS || '' } = {}) {
    this.dir = dataDir; this.subject = subject; this.log = log; this.extraHosts = extraHosts;
    this.subsFile = path.join(dataDir, 'push-subs.json');
    this.notesFile = path.join(dataDir, 'notifications.jsonl');
    this.vapid = loadVapid(dataDir);
  }
  subs() { try { return JSON.parse(fs.readFileSync(this.subsFile, 'utf8')); } catch { return []; } }
  saveSubs(list) { fs.writeFileSync(this.subsFile + '.tmp', JSON.stringify(list, null, 2), { mode: 0o600 }); fs.renameSync(this.subsFile + '.tmp', this.subsFile); }

  /** 推播服務主機白名單：Chrome／Firefox／Safari／Edge 的，加上 PUSH_ENDPOINT_HOSTS（逗號分隔，可用 *.example.com） */
  endpointAllowed(host) {
    if (!host) return false;
    const match = pat => pat.startsWith('*.') ? host.endsWith(pat.slice(1)) || host === pat.slice(2) : host === pat;
    if (String(this.extraHosts || '').split(',').map(x => x.trim().toLowerCase()).filter(Boolean).some(match)) return true;   // 管理員明寫的照單全收（測試用假服務也走這）
    if (/^[\d.]+$|^\[|localhost$/.test(host)) return false;
    return ['fcm.googleapis.com', 'android.googleapis.com', 'updates.push.services.mozilla.com', 'push.services.mozilla.com',
      'web.push.apple.com', '*.push.apple.com', '*.notify.windows.com', '*.wns.windows.com'].some(match);
  }
  /** 驗格式後存；同一個 endpoint 換帳號就改綁 */
  subscribe(email, sub, ua = '') {
    const endpoint = String(sub?.endpoint || '');
    if (!/^https:\/\//.test(endpoint) || endpoint.length > 1000) throw new Error('訂閱網址不對');
    // ★12-03 資安審查 M4：伺服器會對這個網址發 POST，不能讓登入者拿它當內網探測器；只收瀏覽器廠商的推播服務
    let host = ''; try { host = new URL(endpoint).hostname.toLowerCase(); } catch { throw new Error('訂閱網址不對'); }
    if (!this.endpointAllowed(host)) throw new Error('訂閱網址不是已知的推播服務：' + host);
    const keys = { p256dh: String(sub?.keys?.p256dh || ''), auth: String(sub?.keys?.auth || '') };
    if (unb64u(keys.p256dh).length !== 65 || unb64u(keys.auth).length < 16) throw new Error('訂閱金鑰格式不對');
    const list = this.subs().filter(s => s.endpoint !== endpoint);
    list.push({ endpoint, keys, email, ua: String(ua).slice(0, 160), at: Date.now() });
    this.saveSubs(list);
    return list.filter(s => s.email === email).length;
  }
  unsubscribe(email, endpoint) {
    const list = this.subs();
    const keep = list.filter(s => !(s.endpoint === endpoint && s.email === email));
    if (keep.length !== list.length) this.saveSubs(keep);
    return list.length - keep.length;
  }
  countFor(email) { return this.subs().filter(s => s.email === email).length; }

  /** 記一則通知並推給 to 裡每個帳號的所有裝置。回 { note, id, sent, failed, removed, devices } */
  async notify({ to, title, body, url, tag, source }) {
    const emails = [...new Set((Array.isArray(to) ? to : [to]).map(e => String(e || '').toLowerCase()).filter(Boolean))];
    if (!emails.length) throw new Error('沒有收件帳號');
    const note = { id: crypto.randomUUID(), ts: Date.now(), to: emails, title: String(title || '通知').slice(0, 120), body: String(body || '').slice(0, 20000), url: url && /^(https?:\/\/|\.?\/)/i.test(String(url)) ? String(url).slice(0, 500) : null, tag: tag ? String(tag).slice(0, 64) : null, source: source ? String(source).slice(0, 64) : null };
    fs.appendFileSync(this.notesFile, JSON.stringify(note) + '\n', { mode: 0o600 });
    // 推播只帶摘要（加密後上限約 4KB），全文在 agent-web 的通知清單看
    const payload = { id: note.id, title: note.title, body: note.body.length > 400 ? note.body.slice(0, 397) + '…' : note.body, tag: note.tag || note.id, url: note.url };
    const targets = this.subs().filter(s => emails.includes(s.email));
    const results = await Promise.all(targets.map(s => sendPush(s, payload, { vapid: this.vapid, subject: this.subject, topic: note.tag }).then(r => ({ s, r }))));
    const gone = results.filter(x => x.r.gone).map(x => x.s.endpoint);
    if (gone.length) this.saveSubs(this.subs().filter(s => !gone.includes(s.endpoint)));
    for (const { s, r } of results) if (!r.ok) this.log('push 失敗', s.email, new URL(s.endpoint).host, r.status, r.error || '');
    return { note, id: note.id, devices: targets.length, sent: results.filter(x => x.r.ok).length, failed: results.filter(x => !x.r.ok).length, removed: gone.length };
  }

  /** 這個帳號最近的通知（新的在前） */
  list(email, limit = 50) {
    let lines;
    try { lines = fs.readFileSync(this.notesFile, 'utf8').trim().split('\n'); } catch { return []; }
    const out = [];
    for (let i = lines.length - 1; i >= 0 && out.length < limit; i--) {
      try { const n = JSON.parse(lines[i]); if (n.to?.includes(email)) out.push(n); } catch {}
    }
    return out;
  }
}
