(function (root) {
  const DEFAULT_QUEUE_KEY = "pems_teacher_offline_att_queue";
  const DEFAULT_FAILED_KEY = "pems_teacher_offline_att_failed";

  function createId() {
    if (root.crypto && typeof root.crypto.randomUUID === "function") {
      return root.crypto.randomUUID();
    }
    return `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  }

  function create(storage, options = {}) {
    const queueKey = options.queueKey || DEFAULT_QUEUE_KEY;
    const failedKey = options.failedKey || DEFAULT_FAILED_KEY;
    const maxItems = options.maxItems || 500;
    const idFactory = options.idFactory || createId;

    function readStored(key) {
      try {
        const raw = storage.getItem(key);
        const parsed = raw ? JSON.parse(raw) : [];
        return Array.isArray(parsed) ? parsed : [];
      } catch (_) {
        return [];
      }
    }

    function writeStored(key, items) {
      try {
        if (!items || !items.length) storage.removeItem(key);
        else storage.setItem(key, JSON.stringify(items));
        return true;
      } catch (_) {
        return false;
      }
    }

    function read() {
      const items = readStored(queueKey);
      let changed = false;
      const migrated = items.map((item) => {
        if (!item || typeof item !== "object") return item;
        const payload = item.payload && typeof item.payload === "object" ? { ...item.payload } : {};
        const requestId = item.requestId || payload.request_id || idFactory();
        if (item.requestId !== requestId || payload.request_id !== requestId) changed = true;
        payload.request_id = requestId;
        return { ...item, payload, requestId };
      });
      if (changed) writeStored(queueKey, migrated);
      return migrated;
    }

    function write(items) {
      return writeStored(queueKey, Array.isArray(items) ? items : []);
    }

    function enqueue(selectedDate, payload) {
      const items = read();
      const requestId = (payload && payload.request_id) || idFactory();
      const duplicate = items.find((item) => item && item.requestId === requestId);
      if (duplicate) return { ok: true, item: duplicate, duplicate: true };
      if (items.length >= maxItems) return { ok: false, reason: "queue_full" };
      const safePayload = { ...(payload || {}), request_id: requestId };
      const item = { selectedDate, payload: safePayload, requestId, ts: Date.now() };
      if (!write([...items, item])) return { ok: false, reason: "storage_unavailable" };
      return { ok: true, item, duplicate: false };
    }

    function readFailed() {
      return readStored(failedKey);
    }

    function writeFailed(items) {
      return writeStored(failedKey, Array.isArray(items) ? items : []);
    }

    function fail(item, reason) {
      const failed = readFailed();
      failed.push({ ...item, reason: String(reason || "The server rejected this attendance update.").slice(0, 500), failedAt: Date.now() });
      return writeFailed(failed);
    }

    function dismissFailed(requestId) {
      return writeFailed(readFailed().filter((item) => item.requestId !== requestId));
    }

    function classifyResponse(status, redirected, contentType) {
      if (status === 401 || redirected || String(contentType || "").includes("text/html")) return "auth";
      if (status >= 200 && status < 300) return "success";
      if (status === 408 || status === 429 || status >= 500) return "retry";
      if (status >= 400 && status < 500) return "failed";
      return "retry";
    }

    return { read, write, enqueue, readFailed, writeFailed, fail, dismissFailed, classifyResponse, maxItems };
  }

  root.PemsTeacherOfflineQueue = { create };
  if (typeof module !== "undefined" && module.exports) module.exports = { create };
})(typeof window !== "undefined" ? window : globalThis);
