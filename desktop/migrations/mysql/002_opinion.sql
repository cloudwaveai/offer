CREATE TABLE IF NOT EXISTS opinion_jobs (
 post_id BIGINT NOT NULL, input_hash CHAR(64) NOT NULL, token CHAR(32) NOT NULL,
 origin VARCHAR(16) NOT NULL, status VARCHAR(24) NOT NULL,
 input_json LONGTEXT NOT NULL, prompt_text LONGTEXT NOT NULL,
 requested_at DOUBLE NOT NULL, started_at DOUBLE, finished_at DOUBLE,
 result_json LONGTEXT NOT NULL, error VARCHAR(500) NOT NULL DEFAULT '',
 model_json LONGTEXT NOT NULL, risk_level VARCHAR(16) NOT NULL DEFAULT '',
 is_negative INT NOT NULL DEFAULT 0, PRIMARY KEY(post_id,input_hash),
 FOREIGN KEY(post_id) REFERENCES posts(id), INDEX opinion_pending(status,origin,requested_at));
CREATE TABLE IF NOT EXISTS opinion_batches (
 id CHAR(32) PRIMARY KEY, filters_json LONGTEXT NOT NULL, max_id BIGINT NOT NULL,
 cursor_id BIGINT NOT NULL DEFAULT 0, total BIGINT NOT NULL, scanned BIGINT NOT NULL DEFAULT 0,
 queued BIGINT NOT NULL DEFAULT 0, status VARCHAR(24) NOT NULL,
 created_at DOUBLE NOT NULL, finished_at DOUBLE, error VARCHAR(500) NOT NULL DEFAULT '',
 INDEX opinion_batches_pending(status,created_at));
