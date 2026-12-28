/** Memory-only Local transport. Cookies are HttpOnly; no central imports. */
export class LocalError extends Error {
  constructor(code, status = 0, currentRevision = null, rejection = null) { super(code); this.code = code; this.status = status; this.currentRevision = currentRevision; this.rejection = rejection; if(code==="connection_lost")this.publicMessage="The connection could not be confirmed. Your input is kept. Check the saved status before starting the action again."; }
}
export class LocalClient {
  constructor(fetcher = globalThis.fetch.bind(globalThis)) { this.fetcher = fetcher; this.epoch = 0; this.session = null; this.binding = null; this.onSessionLoss = null; this._sessionLosses = new WeakSet(); }
  invalidate() { this.epoch += 1; this.session = null; }
  isSessionLoss(error) { return this._sessionLosses.has(error); }
  loseSession(error, session, epoch, binding = null) {
    // Called only after call() proved the exact session/epoch is still current.
    // Notify this request immediately, independent of siblings or route owners.
    this.invalidate();
    if (binding) this.binding = binding;
    if (session) {
      this._sessionLosses.add(error);
      this.onSessionLoss?.(error, { session, epoch, invalidatedEpoch: this.epoch });
    }
    return error;
  }
  async call(path, { method = "GET", body, bootstrap = false, sessionProbe = false, fleetGeneration = null, timeoutMs = 10000, signal = null, raw = null, sha256 = null } = {}) {
    const epoch = this.epoch, session = this.session;
    const headers = { Accept: "application/json" };
    if(fleetGeneration!==null)headers["X-SPL-Fleet-Generation"]=fleetGeneration;
    if (body !== undefined) headers["Content-Type"] = "application/json";
    if (raw !== null) { headers['Content-Type']='application/octet-stream';headers['X-Content-SHA256']=sha256; }
    if (session) { headers["X-CSRF-Token"] = session.csrf; headers["X-SPL-Generation"] = session.generation; }
    const timeout = new AbortController();
    const abort=()=>timeout.abort();signal?.addEventListener('abort',abort,{once:true});if(signal?.aborted)abort();
    const timer = setTimeout(() => timeout.abort(), Math.min(120000,Math.max(1000,timeoutMs)));
    let response;
    try { response = await this.fetcher(`/personal/v1${path}`, { method, headers, body: raw!==null?raw:body === undefined ? undefined : JSON.stringify(body), credentials: "same-origin", cache: "no-store", signal: timeout.signal }); }
    catch { if (epoch !== this.epoch) throw new LocalError("stale_response"); throw new LocalError("connection_lost"); }
    finally { clearTimeout(timer);signal?.removeEventListener('abort',abort); }
    if (epoch !== this.epoch || session !== this.session) throw new LocalError("stale_response");
    const install = response.headers.get("X-SPL-Installation"), generation = response.headers.get("X-SPL-Generation");
    if (session && (session.installation_id !== install || session.generation !== generation)) { throw this.loseSession(new LocalError(session.installation_id === install ? "process_restarted" : "identity_mismatch", 401), session, epoch, { installation_id: install, generation }); }
    const value = await response.json().catch(() => null);
    if (epoch !== this.epoch || session !== this.session) throw new LocalError("stale_response");
    if (!value || value.installation_id !== install || value.generation !== generation) throw new LocalError("invalid_response");
    if (!session || sessionProbe || bootstrap) this.binding = { installation_id: install, generation };
    if (!response.ok) {
      const posted = path==='/resource-boundary/force'?body?.request:path==='/resource-boundary/operations'?body:null;
      const proof=value.error?.rejection;
      const rejection=posted&&proof&&Object.keys(proof).sort().join(',')==='operation_id,outcome,request_digest'&&proof.outcome==='not_accepted'&&proof.operation_id===posted.operation_id&&proof.request_digest===posted.request_digest?proof:null;
      const error = new LocalError(value.error?.code || "request_failed", response.status, value.error?.current_revision, rejection);
      if(['/hub','/telemetry','/python/','/functions','/agents','/skills','/registry/','/model-api/','/local-ai/','/task-models','/media/','/sandbox/','/chats','/chat-providers','/experience/','/studio/','/processes/','/process-runs/','/desktop/','/context-','/context/','/solution-sources/','/workload-profiles'].some(prefix=>path.startsWith(prefix)))error.publicMessage=value.error?.message;
      error.details=value.error?.details;
      if (response.status === 401 && !bootstrap) throw this.loseSession(error, session, epoch);
      throw error;
    }
    return value.data;
  }
  async probe() { const data = await this.call("/session", { sessionProbe: true }); this.session = data; this.epoch += 1; return data; }
  async connect(code) { this.invalidate(); const data = await this.call("/bootstrap/exchange", { method: "POST", body: { code, ...this.binding }, bootstrap: true }); this.session = data; this.epoch += 1; return data; }
  async logout() { const epoch = this.epoch, session = this.session; try { await this.call("/session", { method: "DELETE" }); } finally { if (this.epoch === epoch && this.session === session) this.invalidate(); } }
  async rotate() { const data = await this.call("/session/rotate", { method: "POST" }); this.session = data; this.epoch += 1; return data; }
}
export function operationKey() {
  const bytes = crypto.getRandomValues(new Uint8Array(16)); let ms = BigInt(Date.now());
  for (let i = 5; i >= 0; i -= 1) { bytes[i] = Number(ms & 255n); ms >>= 8n; }
  bytes[6] = (bytes[6] & 15) | 112; bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, v => v.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
}
export function escapeText(value) { return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]); }

export {hasContent} from './content.js';
