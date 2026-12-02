CREATE TABLE IF NOT EXISTS media_schema_migrations (version VARCHAR(100) PRIMARY KEY, applied_at DOUBLE NOT NULL);
CREATE TABLE IF NOT EXISTS plans (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, platform VARCHAR(24) NOT NULL, keyword VARCHAR(100) NOT NULL,
 options LONGTEXT NOT NULL, enabled INT NOT NULL DEFAULT 0, interval_minutes INT NOT NULL DEFAULT 1440,
 next_run DOUBLE NOT NULL DEFAULT 0, watermark LONGTEXT NOT NULL DEFAULT (''), UNIQUE(platform,keyword), INDEX plans_due(enabled,next_run));
CREATE TABLE IF NOT EXISTS tasks (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, plan_id BIGINT, platform VARCHAR(24) NOT NULL, keyword VARCHAR(100) NOT NULL,
 options LONGTEXT NOT NULL, status VARCHAR(24) NOT NULL DEFAULT 'pending', created_at DOUBLE NOT NULL,
 started_at DOUBLE, finished_at DOUBLE, heartbeat_at DOUBLE, collected INT NOT NULL DEFAULT 0,
 saved INT NOT NULL DEFAULT 0, duplicates INT NOT NULL DEFAULT 0, irrelevant INT NOT NULL DEFAULT 0,
 cancel_requested INT NOT NULL DEFAULT 0, message LONGTEXT NOT NULL DEFAULT (''), reason VARCHAR(100) NOT NULL DEFAULT '',
 report_url LONGTEXT NOT NULL DEFAULT (''), report_state VARCHAR(100) NOT NULL DEFAULT '',
 FOREIGN KEY(plan_id) REFERENCES plans(id) ON DELETE SET NULL,
 INDEX task_status(status,created_at), INDEX tasks_platform_id(platform,id), INDEX tasks_active_keyword(platform,keyword,status),
 INDEX tasks_pending_id(status,id), INDEX tasks_plan(plan_id));
CREATE TABLE IF NOT EXISTS posts (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, platform VARCHAR(24) NOT NULL, platform_id VARCHAR(256) NOT NULL,
 title LONGTEXT NOT NULL DEFAULT (''), content LONGTEXT NOT NULL, author VARCHAR(1024) NOT NULL DEFAULT '',
 source_url LONGTEXT NOT NULL, published_at VARCHAR(100), crawled_at DOUBLE NOT NULL,
 sentiment VARCHAR(24) NOT NULL, sentiment_score DOUBLE NOT NULL, fingerprint CHAR(16) NOT NULL,
 duplicate_of BIGINT, data LONGTEXT NOT NULL, UNIQUE(platform,platform_id),
 INDEX post_source_time(platform,crawled_at), INDEX posts_platform_id(platform,id),
 INDEX posts_visible_platform(platform,duplicate_of,id), INDEX posts_fingerprint_time(duplicate_of,crawled_at,id), INDEX posts_dependents(duplicate_of));
CREATE TABLE IF NOT EXISTS task_posts (
 task_id BIGINT NOT NULL, post_id BIGINT NOT NULL, PRIMARY KEY(task_id,post_id),
 FOREIGN KEY(task_id) REFERENCES tasks(id), FOREIGN KEY(post_id) REFERENCES posts(id));
CREATE TABLE IF NOT EXISTS platform_state (
 platform VARCHAR(24) PRIMARY KEY, blocked INT NOT NULL DEFAULT 0, message LONGTEXT NOT NULL DEFAULT (''), updated_at DOUBLE NOT NULL);
CREATE TABLE IF NOT EXISTS worker_state (id BIGINT PRIMARY KEY, heartbeat_at DOUBLE NOT NULL, CHECK(id=1));
CREATE TABLE IF NOT EXISTS safety_state (platform VARCHAR(24) PRIMARY KEY, next_action_at DOUBLE NOT NULL DEFAULT 0,
 next_task_at DOUBLE NOT NULL DEFAULT 0, anomalies INT NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS safety_actions (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, task_id BIGINT NOT NULL, platform VARCHAR(24) NOT NULL, kind VARCHAR(32) NOT NULL,
 started_at DOUBLE NOT NULL, finished_at DOUBLE, outcome VARCHAR(32) NOT NULL DEFAULT 'reserved', detail VARCHAR(200) NOT NULL DEFAULT '',
 INDEX safety_actions_window(platform,started_at));
CREATE TABLE IF NOT EXISTS baidu_search_pages (
 task_id BIGINT NOT NULL, page_offset INT NOT NULL, keyword VARCHAR(100) NOT NULL, page_url LONGTEXT NOT NULL,
 captured_at DOUBLE NOT NULL, related_json LONGTEXT NOT NULL, PRIMARY KEY(task_id,page_offset), FOREIGN KEY(task_id) REFERENCES tasks(id));
CREATE TABLE IF NOT EXISTS baidu_page_results (
 task_id BIGINT NOT NULL, page_offset INT NOT NULL, records_json LONGTEXT NOT NULL, captured_at DOUBLE NOT NULL,
 PRIMARY KEY(task_id,page_offset), FOREIGN KEY(task_id,page_offset) REFERENCES baidu_search_pages(task_id,page_offset));
CREATE TABLE IF NOT EXISTS baidu_result_archives (
 task_id BIGINT PRIMARY KEY, state VARCHAR(32) NOT NULL, error LONGTEXT NOT NULL DEFAULT (''), updated_at DOUBLE NOT NULL,
 FOREIGN KEY(task_id) REFERENCES tasks(id));
CREATE TABLE IF NOT EXISTS baidu_versions (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, post_id BIGINT NOT NULL, content_hash CHAR(64) NOT NULL,
 title LONGTEXT NOT NULL, content LONGTEXT NOT NULL, fingerprint CHAR(16) NOT NULL,
 possible_duplicate_of BIGINT, similarity_kind VARCHAR(32) NOT NULL, first_seen DOUBLE NOT NULL, last_seen DOUBLE NOT NULL,
 UNIQUE(post_id,content_hash), FOREIGN KEY(post_id) REFERENCES posts(id), FOREIGN KEY(possible_duplicate_of) REFERENCES posts(id),
 INDEX baidu_version_hash(content_hash,id));
CREATE TABLE IF NOT EXISTS baidu_articles (
 post_id BIGINT PRIMARY KEY, identity_key LONGTEXT NOT NULL, identity_kind VARCHAR(24) NOT NULL, canonical_url LONGTEXT NOT NULL,
 first_seen DOUBLE NOT NULL, last_seen DOUBLE NOT NULL, seen_count BIGINT NOT NULL DEFAULT 0, latest_version_id BIGINT,
 FOREIGN KEY(post_id) REFERENCES posts(id), FOREIGN KEY(latest_version_id) REFERENCES baidu_versions(id));
CREATE TABLE IF NOT EXISTS baidu_keys (
 `key` CHAR(64) PRIMARY KEY, post_id BIGINT NOT NULL, FOREIGN KEY(post_id) REFERENCES posts(id));
CREATE TABLE IF NOT EXISTS baidu_aliases (
 url LONGTEXT NOT NULL, post_id BIGINT NOT NULL,
 url_hash BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(url,256))) STORED,
 UNIQUE(url_hash), FOREIGN KEY(post_id) REFERENCES posts(id), INDEX baidu_alias_post(post_id));
CREATE TABLE IF NOT EXISTS baidu_merges (
 post_id BIGINT PRIMARY KEY, canonical_post_id BIGINT NOT NULL,
 FOREIGN KEY(post_id) REFERENCES posts(id), FOREIGN KEY(canonical_post_id) REFERENCES posts(id),
 CHECK(post_id<>canonical_post_id), INDEX baidu_merge_root(canonical_post_id,post_id));
CREATE TABLE IF NOT EXISTS baidu_fingerprint_blocks (
 block_no INT NOT NULL, block_value INT NOT NULL, version_id BIGINT NOT NULL,
 PRIMARY KEY(block_no,block_value,version_id), FOREIGN KEY(version_id) REFERENCES baidu_versions(id));
CREATE TABLE IF NOT EXISTS baidu_occurrences (
 id BIGINT PRIMARY KEY AUTO_INCREMENT, task_id BIGINT NOT NULL, post_id BIGINT NOT NULL, version_id BIGINT NOT NULL,
 page_offset INT NOT NULL, position INT, source_key CHAR(64) NOT NULL, source_url LONGTEXT NOT NULL,
 data LONGTEXT NOT NULL, captured_at DOUBLE, legacy INT NOT NULL DEFAULT 0,
 position_key INT GENERATED ALWAYS AS (COALESCE(position,0)) STORED,
 UNIQUE(task_id,page_offset,position_key,source_key), FOREIGN KEY(task_id) REFERENCES tasks(id),
 FOREIGN KEY(post_id) REFERENCES posts(id), FOREIGN KEY(version_id) REFERENCES baidu_versions(id),
 INDEX baidu_occurrence_post(post_id,id), INDEX baidu_occurrence_task(task_id,page_offset,id));
CREATE OR REPLACE VIEW media_post_records AS SELECT p.id,p.platform,p.platform_id,
 COALESCE(v.title,p.title) AS title,COALESCE(v.content,p.content) AS content,
 p.author,p.source_url,p.published_at,p.crawled_at,p.sentiment,p.sentiment_score,p.fingerprint,p.duplicate_of,
 CASE WHEN v.id IS NULL THEN p.data ELSE JSON_MERGE_PATCH(CAST(p.data AS JSON),JSON_OBJECT('title',v.title,'content',v.content)) END AS data
 FROM posts p LEFT JOIN baidu_articles a ON a.post_id=p.id AND p.platform='baidu' LEFT JOIN baidu_versions v ON v.id=a.latest_version_id;
CREATE OR REPLACE VIEW baidu_related_records AS SELECT p.task_id,p.page_offset,p.keyword,p.page_url,p.captured_at,
 j.term,j.url,j.region,j.position,COALESCE(j.section,'related_search') AS section
 FROM baidu_search_pages p JOIN JSON_TABLE(p.related_json,'$[*]' COLUMNS(
 term VARCHAR(200) PATH '$.term',url VARCHAR(8192) PATH '$.url',region VARCHAR(24) PATH '$.region',
 position INT PATH '$.position',section VARCHAR(32) PATH '$.section')) j ON TRUE;
CREATE OR REPLACE VIEW baidu_snapshot_records AS SELECT r.task_id,r.page_offset,
 CASE WHEN JSON_TYPE(JSON_EXTRACT(j.value,'$.occurrence_id'))='INTEGER' THEN
 JSON_SET(j.value,'$.id',o.post_id,'$.platform','baidu','$.platform_id',p.platform_id,
 '$.title',v.title,'$.content',v.content,'$.author',COALESCE(JSON_UNQUOTE(JSON_EXTRACT(o.data,'$.author')),''),
 '$.source_url',o.source_url,'$.published_at',JSON_EXTRACT(o.data,'$.published_at'),
 '$.crawled_at',o.captured_at,'$.duplicate_of',NULL,
 '$.data',JSON_MERGE_PATCH(CAST(o.data AS JSON),JSON_OBJECT('title',v.title,'content',v.content)),
 '$.page_offset',o.page_offset,'$.position',o.position) ELSE j.value END AS value
 FROM baidu_page_results r JOIN JSON_TABLE(r.records_json,'$[*]' COLUMNS(value JSON PATH '$')) j ON TRUE
 LEFT JOIN baidu_occurrences o ON o.id=JSON_EXTRACT(j.value,'$.occurrence_id') AND o.task_id=r.task_id AND o.page_offset=r.page_offset
 LEFT JOIN posts p ON p.id=o.post_id LEFT JOIN baidu_versions v ON v.id=o.version_id;
