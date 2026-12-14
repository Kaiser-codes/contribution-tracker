-- Per-project Team Leader access. The global users.role stays
-- ('admin' / 'contributor'); whether a contributor leads a specific
-- project is recorded on their membership of that project, so the same
-- person can be a team leader of one project and a plain member of
-- another. Existing memberships default to plain members.
ALTER TABLE project_members ADD COLUMN access_level TEXT NOT NULL DEFAULT 'member'
  CHECK (access_level IN ('member','team_leader'));
CREATE INDEX idx_members_leader ON project_members(access_level, membership_status);
