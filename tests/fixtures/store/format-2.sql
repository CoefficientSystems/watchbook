-- A store at format 2, as Watchbook creates it after 0.1.0a2, frozen for the upgrade
-- tests (tests/store/test_sql_store.py). Never edit it: stores made at format 2 hold
-- exactly this. Made by SqlStore(create=True) at store format 2, dumped with sqlite3.
CREATE TABLE meta (
	"key" VARCHAR(64) NOT NULL, 
	value TEXT NOT NULL, 
	PRIMARY KEY ("key")
);
CREATE TABLE page_texts (
	id INTEGER NOT NULL, 
	text_hash VARCHAR(80) NOT NULL, 
	text TEXT NOT NULL, 
	first_seen VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (text_hash)
);
CREATE TABLE proposals (
	id INTEGER NOT NULL, 
	kind VARCHAR(16) NOT NULL, 
	"table" VARCHAR(64) NOT NULL, 
	rid VARCHAR(64), 
	field VARCHAR(64), 
	record_version INTEGER, 
	current_value JSON, 
	value JSON, 
	fields JSON, 
	origin VARCHAR(16) NOT NULL, 
	run TEXT, 
	confidence VARCHAR(8), 
	reason TEXT NOT NULL, 
	evidence JSON, 
	quote_check JSON, 
	proposer_meta JSON NOT NULL, 
	note TEXT NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	created_at VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_proposals_kind CHECK ("kind" IN ('set', 'create', 'retire', 'unretire')), 
	CONSTRAINT ck_proposals_origin CHECK ("origin" IN ('cli', 'mcp', 'undo', 'import', 'ingest', 'rule', 'lint', 'watch')), 
	CONSTRAINT ck_proposals_confidence CHECK ("confidence" IN ('high', 'medium', 'low')), 
	CONSTRAINT ck_proposals_status CHECK ("status" IN ('pending', 'accepted', 'rejected', 'stale', 'superseded', 'already'))
);
CREATE INDEX ix_proposals_target ON proposals ("table", rid, field);
CREATE INDEX ix_proposals_status ON proposals (status);
CREATE TABLE records (
	id INTEGER NOT NULL, 
	"table" VARCHAR(64) NOT NULL, 
	rid VARCHAR(64) NOT NULL, 
	data JSON NOT NULL, 
	version INTEGER NOT NULL, 
	created_at VARCHAR(32) NOT NULL, 
	updated_at VARCHAR(32) NOT NULL, 
	retired_at VARCHAR(32), 
	PRIMARY KEY (id), 
	UNIQUE (rid)
);
CREATE INDEX ix_records_table ON records ("table");
CREATE TABLE sources (
	id INTEGER NOT NULL, 
	url TEXT NOT NULL, 
	title TEXT, 
	first_seen VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (url)
);
CREATE TABLE claims (
	id INTEGER NOT NULL, 
	"table" VARCHAR(64) NOT NULL, 
	rid VARCHAR(64) NOT NULL, 
	field VARCHAR(64), 
	value JSON, 
	source_id INTEGER NOT NULL, 
	quote TEXT NOT NULL, 
	quote_check JSON, 
	confidence VARCHAR(8), 
	proposal_id INTEGER, 
	recorded_at VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_claims_confidence CHECK ("confidence" IN ('high', 'medium', 'low')), 
	FOREIGN KEY(source_id) REFERENCES sources (id), 
	FOREIGN KEY(proposal_id) REFERENCES proposals (id)
);
CREATE INDEX ix_claims_target ON claims ("table", rid, field);
CREATE TABLE events (
	id INTEGER NOT NULL, 
	at VARCHAR(32) NOT NULL, 
	actor TEXT NOT NULL, 
	op VARCHAR(16) NOT NULL, 
	"table" VARCHAR(64), 
	rid VARCHAR(64), 
	field VARCHAR(64), 
	"before" JSON, 
	"after" JSON, 
	proposal_id INTEGER, 
	version INTEGER, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_events_op CHECK ("op" IN ('seed', 'create', 'set', 'retire', 'unretire')), 
	FOREIGN KEY(proposal_id) REFERENCES proposals (id)
);
CREATE INDEX ix_events_target ON events ("table", rid);
CREATE TABLE reviews (
	id INTEGER NOT NULL, 
	proposal_id INTEGER NOT NULL, 
	decision VARCHAR(8) NOT NULL, 
	final_value JSON, 
	reviewer TEXT NOT NULL, 
	note TEXT NOT NULL, 
	spot_check BOOLEAN NOT NULL, 
	bulk BOOLEAN NOT NULL, 
	seed INTEGER, 
	decided_at VARCHAR(32) NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT ck_reviews_decision CHECK ("decision" IN ('accept', 'reject', 'edit')), 
	FOREIGN KEY(proposal_id) REFERENCES proposals (id)
);
CREATE INDEX ix_reviews_proposal ON reviews (proposal_id);
INSERT INTO meta ("key", value) VALUES ('store_format', '2');
