CREATE TABLE IF NOT EXISTS opinion_jobs (
 post_id INTEGER NOT NULL REFERENCES posts(id), input_hash TEXT NOT NULL, token TEXT NOT NULL,
 origin TEXT NOT NULL, status TEXT NOT NULL, input_json TEXT NOT NULL, prompt_text TEXT NOT NULL,
 requested_at REAL NOT NULL, started_at REAL, finished_at REAL,
 result_json TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', model_json TEXT NOT NULL,
 risk_level TEXT NOT NULL DEFAULT '', is_negative INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(post_id,input_hash));
CREATE INDEX IF NOT EXISTS opinion_pending ON opinion_jobs(status,origin,requested_at);
CREATE TABLE IF NOT EXISTS opinion_batches (
 id TEXT PRIMARY KEY, filters_json TEXT NOT NULL, max_id INTEGER NOT NULL,
 cursor_id INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL, scanned INTEGER NOT NULL DEFAULT 0,
 queued INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, created_at REAL NOT NULL,
 finished_at REAL, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS opinion_batches_pending ON opinion_batches(status,created_at);
