CREATE TABLE teams (
	id CHAR(32) NOT NULL,
	name LONGTEXT NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE users (
	id CHAR(32) NOT NULL,
	email VARCHAR(320) NOT NULL,
	display_name LONGTEXT NOT NULL,
	password_hash LONGTEXT NOT NULL,
	created_at BIGINT NOT NULL,
	last_login_at BIGINT,
	PRIMARY KEY (id),
	UNIQUE (email)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE auth_signing_key (
	id INTEGER NOT NULL AUTO_INCREMENT,
	secret LONGTEXT NOT NULL,
	PRIMARY KEY (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE auth_throttles (
	`key` VARCHAR(512) NOT NULL,
	window_ends_at BIGINT NOT NULL,
	attempts INTEGER NOT NULL,
	PRIMARY KEY (`key`)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_auth_throttles_window_ends_at ON auth_throttles (window_ends_at);

CREATE TABLE translation_cache (
	cache_key VARCHAR(255) NOT NULL,
	translated_text LONGTEXT NOT NULL,
	`lines` JSON NOT NULL,
	model LONGTEXT NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (cache_key)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE glossaries (
	id CHAR(32) NOT NULL,
	name VARCHAR(255) NOT NULL,
	source_lang LONGTEXT NOT NULL,
	target_lang LONGTEXT NOT NULL,
	description LONGTEXT,
	version INTEGER NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	team_id CHAR(32),
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_glossaries_name ON glossaries (name);

CREATE INDEX ix_glossaries_team_id ON glossaries (team_id);

CREATE TABLE meeting (
	id CHAR(32) NOT NULL,
	title LONGTEXT NOT NULL,
	started_at DATETIME(6) NOT NULL,
	last_activity DATETIME(6) NOT NULL,
	expected_chunks INTEGER,
	received_chunks INTEGER NOT NULL,
	final_received BOOL NOT NULL,
	transcript_text LONGTEXT,
	summary_markdown LONGTEXT,
	done BOOL NOT NULL,
	summary_task_queued BOOL NOT NULL,
	word_count INTEGER,
	duration_seconds INTEGER,
	user_agent LONGTEXT,
	summary_length LONGTEXT NOT NULL,
	summary_language_mode LONGTEXT NOT NULL,
	summary_custom_language LONGTEXT,
	context LONGTEXT,
	timezone LONGTEXT,
	processing_stage LONGTEXT,
	processing_total INTEGER,
	speaker_count INTEGER,
	diarization_attempted BOOL NOT NULL,
	client_processing BOOL NOT NULL,
	client_stats LONGTEXT,
	origin LONGTEXT NOT NULL,
	expires_at DATETIME(6),
	owner_hash LONGTEXT,
	team_id CHAR(32),
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_meeting_expires_at ON meeting (expires_at);

CREATE INDEX ix_meeting_team_id ON meeting (team_id);

CREATE TABLE action_proposals (
	id CHAR(32) NOT NULL,
	team_id CHAR(32) NOT NULL,
	actor_id CHAR(32) NOT NULL,
	state LONGTEXT NOT NULL,
	operations JSON NOT NULL,
	effects JSON NOT NULL,
	expires_at BIGINT NOT NULL,
	created_at BIGINT NOT NULL,
	resolved_at BIGINT,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	FOREIGN KEY(actor_id) REFERENCES users (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_action_proposals_actor_id ON action_proposals (actor_id);

CREATE INDEX ix_action_proposals_team_id ON action_proposals (team_id);

CREATE TABLE audit_logs (
	id INTEGER NOT NULL AUTO_INCREMENT,
	team_id CHAR(32),
	actor_id CHAR(32) NOT NULL,
	action LONGTEXT NOT NULL,
	target LONGTEXT,
	ip LONGTEXT,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	FOREIGN KEY(actor_id) REFERENCES users (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_audit_logs_team_id ON audit_logs (team_id);

CREATE TABLE auth_sessions (
	id CHAR(32) NOT NULL,
	user_id CHAR(32) NOT NULL,
	refresh_id CHAR(32) NOT NULL,
	expires_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_auth_sessions_expires_at ON auth_sessions (expires_at);

CREATE INDEX ix_auth_sessions_user_id ON auth_sessions (user_id);

CREATE TABLE meetingtombstone (
	id CHAR(32) NOT NULL,
	title LONGTEXT NOT NULL,
	started_at DATETIME(6) NOT NULL,
	removed_at DATETIME(6) NOT NULL,
	reason LONGTEXT NOT NULL,
	team_id CHAR(32),
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_meetingtombstone_removed_at ON meetingtombstone (removed_at);

CREATE INDEX ix_meetingtombstone_team_id ON meetingtombstone (team_id);

CREATE TABLE team_invites (
	id CHAR(32) NOT NULL,
	token_hash VARCHAR(64) NOT NULL,
	team_id CHAR(32) NOT NULL,
	email LONGTEXT NOT NULL,
	`role` LONGTEXT NOT NULL,
	expires_at BIGINT NOT NULL,
	used_at BIGINT,
	revoked_at BIGINT,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	UNIQUE (token_hash)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_team_invites_team_id ON team_invites (team_id);

CREATE TABLE team_members (
	team_id CHAR(32) NOT NULL,
	user_id CHAR(32) NOT NULL,
	`role` LONGTEXT NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (team_id, user_id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	FOREIGN KEY(user_id) REFERENCES users (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_team_members_user_id ON team_members (user_id);

CREATE TABLE usage_records (
	id INTEGER NOT NULL AUTO_INCREMENT,
	team_id CHAR(32) NOT NULL,
	job_id CHAR(32),
	meeting_id CHAR(32),
	stage LONGTEXT NOT NULL,
	provider LONGTEXT NOT NULL,
	model LONGTEXT NOT NULL,
	status LONGTEXT NOT NULL,
	duration_ms BIGINT NOT NULL,
	input_tokens INTEGER,
	output_tokens INTEGER,
	audio_ms BIGINT,
	cost_microusd BIGINT,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_usage_records_team_id ON usage_records (team_id);

CREATE TABLE media_assets (
	id CHAR(32) NOT NULL,
	meeting_id CHAR(32),
	filename LONGTEXT NOT NULL,
	storage_path LONGTEXT NOT NULL,
	size_bytes BIGINT NOT NULL,
	sha256 LONGTEXT NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	media_info JSON,
	team_id CHAR(32),
	PRIMARY KEY (id),
	FOREIGN KEY(meeting_id) REFERENCES meeting (id) ON DELETE CASCADE,
	FOREIGN KEY(team_id) REFERENCES teams (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_media_assets_meeting_id ON media_assets (meeting_id);

CREATE INDEX ix_media_assets_team_id ON media_assets (team_id);

CREATE TABLE feedback (
	id INTEGER NOT NULL AUTO_INCREMENT,
	meeting_id CHAR(32) NOT NULL,
	feedback_type LONGTEXT NOT NULL,
	suggestion_text LONGTEXT,
	created_at DATETIME(6) NOT NULL,
	status LONGTEXT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(meeting_id) REFERENCES meeting (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_feedback_meeting_id ON feedback (meeting_id);

CREATE TABLE glossary_terms (
	id INTEGER NOT NULL AUTO_INCREMENT,
	glossary_id CHAR(32) NOT NULL,
	source_term LONGTEXT NOT NULL,
	normalized_source LONGTEXT NOT NULL,
	normalized_source_hash BINARY(32) GENERATED ALWAYS AS (UNHEX(SHA2(normalized_source, 256))) STORED,
	target_term LONGTEXT NOT NULL,
	priority INTEGER NOT NULL,
	case_sensitive BOOL NOT NULL DEFAULT 0,
	notes LONGTEXT,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(glossary_id) REFERENCES glossaries (id) ON DELETE CASCADE,
	UNIQUE (glossary_id, normalized_source_hash)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_glossary_terms_glossary_id ON glossary_terms (glossary_id);

CREATE INDEX ix_glossary_terms_normalized_source ON glossary_terms (normalized_source(255));

CREATE TABLE meetingchunk (
	id INTEGER NOT NULL AUTO_INCREMENT,
	meeting_id CHAR(32) NOT NULL,
	chunk_index INTEGER NOT NULL,
	path LONGTEXT NOT NULL,
	text LONGTEXT,
	segments_json LONGTEXT,
	audio_seconds DOUBLE,
	PRIMARY KEY (id),
	FOREIGN KEY(meeting_id) REFERENCES meeting (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_meetingchunk_meeting_id ON meetingchunk (meeting_id);

CREATE TABLE meetingsection (
	id INTEGER NOT NULL AUTO_INCREMENT,
	meeting_id CHAR(32) NOT NULL,
	section_type LONGTEXT NOT NULL,
	title LONGTEXT NOT NULL,
	content LONGTEXT,
	position INTEGER NOT NULL,
	created_at DATETIME(6) NOT NULL,
	updated_at DATETIME(6) NOT NULL,
	is_generating BOOL NOT NULL,
	start_timestamp INTEGER,
	end_timestamp INTEGER,
	speakers LONGTEXT,
	extra_data LONGTEXT,
	PRIMARY KEY (id),
	FOREIGN KEY(meeting_id) REFERENCES meeting (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_meetingsection_meeting_id ON meetingsection (meeting_id);

CREATE TABLE jobs (
	id CHAR(32) NOT NULL,
	asset_id CHAR(32) NOT NULL,
	meeting_id CHAR(32),
	type VARCHAR(10) NOT NULL,
	language LONGTEXT,
	idempotency_key VARCHAR(512) NOT NULL,
	status VARCHAR(12) NOT NULL,
	stage VARCHAR(12) NOT NULL,
	progress INTEGER NOT NULL,
	revision INTEGER NOT NULL,
	attempts INTEGER NOT NULL,
	lease_token CHAR(32),
	lease_expires_at BIGINT,
	attempt_deadline BIGINT,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	error_code LONGTEXT,
	error_message LONGTEXT,
	audio_path LONGTEXT,
	audio_frames INTEGER NOT NULL,
	next_frame INTEGER NOT NULL,
	segment_count INTEGER NOT NULL,
	title LONGTEXT,
	summary_markdown LONGTEXT,
	target_langs JSON NOT NULL DEFAULT ('[]'),
	glossary_id CHAR(32),
	team_id CHAR(32),
	trace_id VARCHAR(32),
	parent_job_id CHAR(32),
	input_snapshot JSON,
	terminology_review BOOL NOT NULL DEFAULT 0,
	PRIMARY KEY (id),
	CONSTRAINT fk_jobs_glossary_id FOREIGN KEY(glossary_id) REFERENCES glossaries (id) ON DELETE SET NULL,
	FOREIGN KEY(meeting_id) REFERENCES meeting (id) ON DELETE CASCADE,
	FOREIGN KEY(asset_id) REFERENCES media_assets (id) ON DELETE CASCADE,
	FOREIGN KEY(parent_job_id) REFERENCES jobs (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	UNIQUE (meeting_id),
	UNIQUE (idempotency_key)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_jobs_asset_id ON jobs (asset_id);

CREATE INDEX ix_jobs_parent_job_id ON jobs (parent_job_id);

CREATE INDEX ix_jobs_status ON jobs (status);

CREATE INDEX ix_jobs_team_id ON jobs (team_id);

CREATE TABLE action_items (
	id CHAR(32) NOT NULL,
	team_id CHAR(32) NOT NULL,
	job_id CHAR(32),
	meeting_id CHAR(32),
	created_by CHAR(32) NOT NULL,
	title LONGTEXT NOT NULL,
	owner_name LONGTEXT,
	due_date LONGTEXT,
	status LONGTEXT NOT NULL,
	version INTEGER NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE SET NULL,
	FOREIGN KEY(meeting_id) REFERENCES meeting (id) ON DELETE SET NULL,
	FOREIGN KEY(created_by) REFERENCES users (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_action_items_team_id ON action_items (team_id);

CREATE TABLE exports (
	id CHAR(32) NOT NULL,
	job_id CHAR(32) NOT NULL,
	format LONGTEXT NOT NULL,
	filename LONGTEXT NOT NULL,
	storage_path LONGTEXT NOT NULL,
	mime_type LONGTEXT NOT NULL,
	size_bytes INTEGER NOT NULL,
	sha256 LONGTEXT NOT NULL,
	options JSON NOT NULL,
	expires_at BIGINT NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_exports_expires_at ON exports (expires_at);

CREATE INDEX ix_exports_job_id ON exports (job_id);

CREATE TABLE speakers (
	id INTEGER NOT NULL AUTO_INCREMENT,
	job_id CHAR(32) NOT NULL,
	label VARCHAR(255) NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	UNIQUE (job_id, label)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE job_events (
	job_id CHAR(32) NOT NULL,
	revision INTEGER NOT NULL,
	payload JSON NOT NULL,
	PRIMARY KEY (job_id, revision),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE job_stages (
	id INTEGER NOT NULL AUTO_INCREMENT,
	job_id CHAR(32) NOT NULL,
	stage VARCHAR(12) NOT NULL,
	status LONGTEXT NOT NULL,
	attempt INTEGER NOT NULL,
	started_at BIGINT NOT NULL,
	finished_at BIGINT,
	metrics JSON NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	UNIQUE (job_id, stage)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE kb_documents (
	id CHAR(32) NOT NULL,
	team_id CHAR(32) NOT NULL,
	job_id CHAR(32),
	meeting_id CHAR(32),
	title LONGTEXT NOT NULL,
	fingerprint LONGTEXT NOT NULL,
	embedding_key LONGTEXT NOT NULL,
	indexed_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	FOREIGN KEY(meeting_id) REFERENCES meeting (id) ON DELETE CASCADE,
	UNIQUE (job_id),
	UNIQUE (meeting_id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_kb_documents_team_id ON kb_documents (team_id);

CREATE TABLE share_links (
	id CHAR(32) NOT NULL,
	token_hash VARCHAR(64) NOT NULL,
	team_id CHAR(32) NOT NULL,
	job_id CHAR(32),
	meeting_id CHAR(32),
	created_by CHAR(32) NOT NULL,
	expires_at BIGINT NOT NULL,
	revoked_at BIGINT,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(team_id) REFERENCES teams (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	FOREIGN KEY(meeting_id) REFERENCES meeting (id) ON DELETE CASCADE,
	FOREIGN KEY(created_by) REFERENCES users (id),
	UNIQUE (token_hash)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_share_links_job_id ON share_links (job_id);

CREATE INDEX ix_share_links_meeting_id ON share_links (meeting_id);

CREATE INDEX ix_share_links_team_id ON share_links (team_id);

CREATE TABLE subtitle_reviews (
	job_id CHAR(32) NOT NULL,
	cue_signature VARCHAR(255) NOT NULL,
	reason LONGTEXT NOT NULL,
	actor_id CHAR(32) NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (job_id, cue_signature),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	FOREIGN KEY(actor_id) REFERENCES users (id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE subtitles (
	id CHAR(32) NOT NULL,
	job_id CHAR(32) NOT NULL,
	format VARCHAR(255) NOT NULL,
	language VARCHAR(255) NOT NULL,
	bilingual BOOL NOT NULL DEFAULT 0,
	revision_version INTEGER NOT NULL,
	storage_path LONGTEXT NOT NULL,
	cue_count INTEGER NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	UNIQUE (job_id, format, language, bilingual)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_subtitles_job_id ON subtitles (job_id);

CREATE TABLE terminology_drafts (
	id CHAR(32) NOT NULL,
	job_id CHAR(32) NOT NULL,
	team_id CHAR(32) NOT NULL,
	state LONGTEXT NOT NULL,
	version INTEGER NOT NULL,
	snapshot_version INTEGER NOT NULL,
	confirmed_at_version INTEGER,
	confirmed_by CHAR(32),
	confirmed_at BIGINT,
	topic_summary LONGTEXT NOT NULL,
	summary_degraded BOOL NOT NULL DEFAULT 0,
	degradation_reason LONGTEXT,
	chunk_count INTEGER NOT NULL,
	model LONGTEXT NOT NULL,
	candidates JSON NOT NULL,
	frozen_snapshot JSON NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(confirmed_by) REFERENCES users (id) ON DELETE SET NULL,
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	FOREIGN KEY(team_id) REFERENCES teams (id),
	UNIQUE (job_id)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_terminology_drafts_team_id ON terminology_drafts (team_id);

CREATE TABLE transcript_revisions (
	id INTEGER NOT NULL AUTO_INCREMENT,
	job_id CHAR(32) NOT NULL,
	version INTEGER NOT NULL,
	parent_version INTEGER,
	source LONGTEXT NOT NULL,
	note LONGTEXT,
	snapshot JSON NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	UNIQUE (job_id, version)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_transcript_revisions_job_id ON transcript_revisions (job_id);

CREATE TABLE transcript_segments (
	id INTEGER NOT NULL AUTO_INCREMENT,
	job_id CHAR(32) NOT NULL,
	position INTEGER NOT NULL,
	start_ms INTEGER NOT NULL,
	end_ms INTEGER NOT NULL,
	text LONGTEXT NOT NULL,
	words JSON NOT NULL,
	speaker_id INTEGER,
	`lines` JSON NOT NULL DEFAULT ('[]'),
	timing_overflow BOOL NOT NULL DEFAULT 0,
	stable_id VARCHAR(32) NOT NULL DEFAULT '',
	source_version INTEGER NOT NULL DEFAULT '1',
	PRIMARY KEY (id),
	FOREIGN KEY(speaker_id) REFERENCES speakers (id),
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	UNIQUE (job_id, position)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE TABLE kb_chunks (
	id INTEGER NOT NULL AUTO_INCREMENT,
	document_id CHAR(32) NOT NULL,
	section LONGTEXT NOT NULL,
	text LONGTEXT NOT NULL,
	terms LONGTEXT NOT NULL,
	embedding LONGBLOB NOT NULL,
	start_ms INTEGER,
	end_ms INTEGER,
	segment_id INTEGER,
	spans JSON NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(document_id) REFERENCES kb_documents (id) ON DELETE CASCADE
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_kb_chunks_document_id ON kb_chunks (document_id);

CREATE TABLE translations (
	id INTEGER NOT NULL AUTO_INCREMENT,
	job_id CHAR(32) NOT NULL,
	segment_id INTEGER NOT NULL,
	target_lang VARCHAR(255) NOT NULL,
	translated_text LONGTEXT NOT NULL,
	`lines` JSON NOT NULL,
	model LONGTEXT NOT NULL,
	glossary_id CHAR(32),
	glossary_version INTEGER NOT NULL,
	cache_key VARCHAR(255) NOT NULL,
	expected_term_count INTEGER NOT NULL,
	hit_term_count INTEGER NOT NULL,
	violation_count INTEGER NOT NULL,
	status LONGTEXT NOT NULL,
	error_message LONGTEXT,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	source_fingerprint VARCHAR(64),
	version INTEGER NOT NULL DEFAULT '1',
	PRIMARY KEY (id),
	FOREIGN KEY(glossary_id) REFERENCES glossaries (id) ON DELETE SET NULL,
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	FOREIGN KEY(segment_id) REFERENCES transcript_segments (id) ON DELETE CASCADE,
	UNIQUE (segment_id, target_lang)
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_translations_cache_key ON translations (cache_key);

CREATE INDEX ix_translations_job_id ON translations (job_id);

CREATE INDEX ix_translations_segment_id ON translations (segment_id);

CREATE INDEX ix_translations_target_lang ON translations (target_lang);

CREATE TABLE glossary_hits (
	id INTEGER NOT NULL AUTO_INCREMENT,
	job_id CHAR(32) NOT NULL,
	segment_id INTEGER NOT NULL,
	translation_id INTEGER,
	glossary_id CHAR(32) NOT NULL,
	term_id INTEGER,
	target_lang LONGTEXT NOT NULL,
	source_term LONGTEXT NOT NULL,
	expected_target LONGTEXT NOT NULL,
	matched BOOL NOT NULL DEFAULT 1,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(glossary_id) REFERENCES glossaries (id) ON DELETE CASCADE,
	FOREIGN KEY(job_id) REFERENCES jobs (id) ON DELETE CASCADE,
	FOREIGN KEY(segment_id) REFERENCES transcript_segments (id) ON DELETE CASCADE,
	FOREIGN KEY(term_id) REFERENCES glossary_terms (id) ON DELETE SET NULL,
	FOREIGN KEY(translation_id) REFERENCES translations (id) ON DELETE CASCADE
)ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE utf8mb4_0900_bin;

CREATE INDEX ix_glossary_hits_glossary_id ON glossary_hits (glossary_id);

CREATE INDEX ix_glossary_hits_job_id ON glossary_hits (job_id);

CREATE INDEX ix_glossary_hits_segment_id ON glossary_hits (segment_id);

CREATE TABLE app_write_lock (id INT PRIMARY KEY) ENGINE=InnoDB;
