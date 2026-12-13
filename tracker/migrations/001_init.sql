CREATE TABLE users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL,
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  email TEXT UNIQUE COLLATE NOCASE,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'contributor' CHECK (role IN ('admin','contributor')),
  account_status TEXT NOT NULL DEFAULT 'pending' CHECK (account_status IN ('pending','active','rejected','deactivated')),
  session_version INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, last_login_at TEXT
);
-- A person. May or may not have a login account.
CREATE TABLE contributors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  full_name TEXT NOT NULL,
  username TEXT,
  email TEXT UNIQUE COLLATE NOCASE,
  user_id INTEGER UNIQUE REFERENCES users(id),
  invite_code TEXT UNIQUE,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  start_date TEXT, target_date TEXT,
  status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN ('planned','active','completed','archived')),
  created_by INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT, archived_at TEXT
);
CREATE TABLE project_members (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  contributor_id INTEGER NOT NULL REFERENCES contributors(id),
  project_role TEXT NOT NULL DEFAULT '',
  responsibilities TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  joined_at TEXT NOT NULL,
  membership_status TEXT NOT NULL DEFAULT 'active' CHECK (membership_status IN ('active','inactive','removed')),
  UNIQUE (project_id, contributor_id),
  UNIQUE (id, project_id)
);
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'todo' CHECK (status IN ('todo','in_progress','done','cancelled')),
  due_date TEXT,
  visible_to_members INTEGER NOT NULL DEFAULT 1,
  created_by INTEGER NOT NULL REFERENCES users(id),
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, completed_at TEXT,
  UNIQUE (id, project_id)
);
CREATE TABLE task_assignees (
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  member_id INTEGER NOT NULL REFERENCES project_members(id),
  PRIMARY KEY (task_id, member_id)
);
CREATE TABLE contributions (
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
  effort_unit TEXT CHECK (effort_unit IS NULL OR effort_unit IN ('hours','points')),
  evidence TEXT NOT NULL DEFAULT '',
  performed_at TEXT NOT NULL,
  recorded_by_user_id INTEGER NOT NULL REFERENCES users(id),
  source TEXT NOT NULL CHECK (source IN ('admin_manual','user_submission')),
  review_status TEXT NOT NULL CHECK (review_status IN ('not_required','pending','approved','rejected')),
  deleted_at TEXT,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  -- the database itself refuses a member or task from a different project
  FOREIGN KEY (member_id, project_id) REFERENCES project_members(id, project_id),
  FOREIGN KEY (task_id, project_id) REFERENCES tasks(id, project_id),
  CHECK (is_completed = (status = 'completed'))
);
CREATE TABLE activity_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor_user_id INTEGER REFERENCES users(id),
  project_id INTEGER REFERENCES projects(id),
  action TEXT NOT NULL, entity_type TEXT NOT NULL, entity_id INTEGER,
  summary TEXT NOT NULL, details TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE login_attempts (key TEXT NOT NULL, attempted_at REAL NOT NULL);
CREATE INDEX idx_members_project ON project_members(project_id);
CREATE INDEX idx_contrib_project ON contributions(project_id, performed_at);
CREATE INDEX idx_contrib_member ON contributions(member_id);
CREATE INDEX idx_tasks_project ON tasks(project_id);
CREATE INDEX idx_logs_project ON activity_logs(project_id, created_at);
CREATE INDEX idx_attempts ON login_attempts(key, attempted_at);
