const { test } = require("node:test");
const assert = require("node:assert/strict");
const { create } = require("./static/teacher-offline-queue.js");

function memoryStorage() {
  const values = new Map();
  return {
    getItem: (key) => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: (key) => values.delete(key),
  };
}

test("queue keeps more than 100 entries without truncation", () => {
  const queue = create(memoryStorage(), { idFactory: (() => { let id = 0; return () => `id-${++id}`; })() });
  for (let index = 0; index < 125; index++) {
    assert.equal(queue.enqueue("2026-12-07", { records: [{ student_id: `student-${index}` }] }).ok, true);
  }
  assert.equal(queue.read().length, 125);
});

test("legacy queue items gain a stable request ID and preserve payload", () => {
  const storage = memoryStorage();
  storage.setItem("pems_teacher_offline_att_queue", JSON.stringify([
    { selectedDate: "2026-12-07", payload: { records: [{ student_id: "old-student" }] }, ts: 1 },
  ]));
  const queue = create(storage, { idFactory: () => "migrated-id" });
  const [item] = queue.read();
  assert.equal(item.requestId, "migrated-id");
  assert.equal(item.payload.request_id, "migrated-id");
  assert.equal(item.payload.records[0].student_id, "old-student");
  assert.equal(queue.read()[0].requestId, "migrated-id");
});

test("queue limit warns instead of dropping saved entries", () => {
  const queue = create(memoryStorage(), { maxItems: 2, idFactory: (() => { let id = 0; return () => `id-${++id}`; })() });
  assert.equal(queue.enqueue("2026-12-07", {}).ok, true);
  assert.equal(queue.enqueue("2026-12-07", {}).ok, true);
  assert.deepEqual(queue.enqueue("2026-12-07", {}), { ok: false, reason: "queue_full" });
  assert.equal(queue.read().length, 2);
});

test("duplicate queue IDs do not create duplicate writes", () => {
  const queue = create(memoryStorage());
  const payload = { request_id: "same-id", records: [] };
  assert.equal(queue.enqueue("2026-12-07", payload).duplicate, false);
  assert.equal(queue.enqueue("2026-12-07", payload).duplicate, true);
  assert.equal(queue.read().length, 1);
});

test("HTTP response classes distinguish success, auth, permanent failure, and retry", () => {
  const queue = create(memoryStorage());
  assert.equal(queue.classifyResponse(200, false, "application/json"), "success");
  assert.equal(queue.classifyResponse(401, false, "application/json"), "auth");
  assert.equal(queue.classifyResponse(200, true, "text/html"), "auth");
  assert.equal(queue.classifyResponse(403, false, "application/json"), "failed");
  assert.equal(queue.classifyResponse(500, false, "application/json"), "retry");
});

test("permanent failures remain visible in a separate list", () => {
  const queue = create(memoryStorage(), { idFactory: () => "failed-id" });
  const { item } = queue.enqueue("2026-12-07", { records: [] });
  assert.equal(queue.fail(item, "Forbidden"), true);
  assert.equal(queue.write([]), true);
  assert.equal(queue.read().length, 0);
  assert.equal(queue.readFailed()[0].reason, "Forbidden");
});
