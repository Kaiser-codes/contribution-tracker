-- Allow 'peso' as an effort unit alongside 'hours' and 'points'.
-- SQLite cannot alter a CHECK constraint, so rebuild the table with the
-- identical schema (new CHECK value only), copy every row across, and
-- recreate its indexes. No other table references contributions, so the
-- swap is safe inside the migration transaction.
CREATE TABLE contributions_new (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  member_id INTEGER NOT NULL,
  task_id INTEGER,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  category TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('pending','in_progress','completed','needs_revision')),
  is_completed INTEGER NOT NULL DEFAULT 0,
  effort_value REAL CHECK (effort_value IS NULL OR effort_value >= 0),
  effort_unit TEXT CHECK (effort_unit IS NULL OR effort_unit IN ('hours','points','peso')),
  evidence TEXT NOT NULL DEFAULT '',
  performed_at TEXT NOT NULL,
  recorded_by_user_id INTEGER NOT NULL REFERENCES users(id),
  source TEXT NOT NULL CHECK (source IN ('admin_manual','user_submission')),
  review_status TEXT NOT NULL CHECK (review_status IN ('not_required','pending','approved','rejected')),
  deleted_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  FOREIGN KEY (member_id, project_id) REFERENCES project_members(id, project_id),
  FOREIGN KEY (task_id, project_id) REFERENCES tasks(id, project_id),
  CHECK (is_completed = (status = 'completed'))
);
INSERT INTO contributions_new SELECT * FROM contributions;
DROP TABLE contributions;
ALTER TABLE contributions_new RENAME TO contributions;
CREATE INDEX idx_contrib_project ON contributions(project_id, performed_at);
CREATE INDEX idx_contrib_member ON contributions(member_id);
