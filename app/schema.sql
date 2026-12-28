-- Chore board database, version 11. db.py upgrades older files.
--
-- Conventions
--   *_at     UTC timestamp, 'YYYY-MM-DDTHH:MM:SSZ'
--   *_on     local calendar date, 'YYYY-MM-DD', in the configured timezone (also on_date, due_date)
--   HH:MM    local time of day (quick_until, from_time, due_time)
--   weekday  0 = Monday .. 6 = Sunday
--   day_types  comma list of home, school, daycare; NULL = every kind of day
-- Rows are switched off with active = 0, never deleted, so history keeps its references.

PRAGMA journal_mode = WAL;       -- stored in the file
PRAGMA foreign_keys = ON;        -- NOT stored: run on every connection
PRAGMA user_version = 11;

CREATE TABLE children (
  id     INTEGER PRIMARY KEY,                   -- never reused: a child taken off the board keeps their row
  name   TEXT NOT NULL,
  color  TEXT NOT NULL DEFAULT 'blue',         -- the favourite colour, a palette name from board.css
  avatar TEXT,                                 -- JSON, the parts in services/avatar.py; NULL = not made yet
  sort   INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  hero_theme TEXT NOT NULL DEFAULT 'knight'    -- the look of the hero page, a key of THEMES in services/hero.py
);

-- Kinds of day: home, school or daycare. On a skip day everyone is at home.

CREATE TABLE child_week (                           -- the usual week; a weekday without a row is a home day
  child_id INTEGER NOT NULL REFERENCES children(id),
  weekday  INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  day_type TEXT NOT NULL CHECK (day_type IN ('school','daycare')),
  PRIMARY KEY (child_id, weekday)
);

CREATE TABLE day_changes (                          -- other than usual, such as a school break; the newest wins
  id       INTEGER PRIMARY KEY,
  child_id INTEGER NOT NULL REFERENCES children(id),
  first_on TEXT NOT NULL,                           -- first day, included
  last_on  TEXT NOT NULL,                           -- last day, included
  day_type TEXT NOT NULL CHECK (day_type IN ('home','school','daycare')),
  CHECK (last_on >= first_on)
);

-- Routines ------------------------------------------------------------------

CREATE TABLE routines (
  id           INTEGER PRIMARY KEY,
  title        TEXT NOT NULL,
  icon         TEXT,
  quick_until  TEXT,                                -- HH:MM
  due_time     TEXT,                                -- HH:MM, NULL = end of day
  quick_bonus  INTEGER NOT NULL DEFAULT 0 CHECK (quick_bonus >= 0),
  auto_approve INTEGER NOT NULL DEFAULT 1,          -- its steps pay at the tap
  active       INTEGER NOT NULL DEFAULT 1,
  sort         INTEGER NOT NULL DEFAULT 0,
  day_types    TEXT,
  from_time    TEXT                                 -- HH:MM, not on the board before then
);

CREATE TABLE routine_children (                     -- who does it
  routine_id INTEGER NOT NULL REFERENCES routines(id),
  child_id   INTEGER NOT NULL REFERENCES children(id),
  PRIMARY KEY (routine_id, child_id)
);

CREATE TABLE routine_days (                         -- which days; every day = seven rows
  routine_id INTEGER NOT NULL REFERENCES routines(id),
  weekday    INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  PRIMARY KEY (routine_id, weekday)
);

CREATE TABLE routine_steps (
  id         INTEGER PRIMARY KEY,
  routine_id INTEGER NOT NULL REFERENCES routines(id),
  title      TEXT NOT NULL,
  icon       TEXT,
  points     INTEGER NOT NULL DEFAULT 1 CHECK (points >= 0),
  sort       INTEGER NOT NULL DEFAULT 0,
  active     INTEGER NOT NULL DEFAULT 1
);

-- Chores, one-off jobs, quests -----------------------------------------------

CREATE TABLE saved_jobs (                           -- jobs a parent puts on the board when they are needed
  id       INTEGER PRIMARY KEY,
  title    TEXT NOT NULL,
  icon     TEXT,
  points   INTEGER NOT NULL CHECK (points >= 0),
  minutes  INTEGER CHECK (minutes > 0),             -- how long it stays on the board; NULL = until the end of the day
  category TEXT,                                    -- the badge it counts for when it is a quest
  active   INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE tasks (
  id                INTEGER PRIMARY KEY,
  child_id          INTEGER REFERENCES children(id),  -- always NULL for a quest
  kind              TEXT NOT NULL CHECK (kind IN ('chore','oneoff','quest')),
  title             TEXT NOT NULL,
  icon              TEXT,
  points            INTEGER NOT NULL CHECK (points >= 0),  -- with choices: the most a choice is worth
  quick_bonus       INTEGER NOT NULL DEFAULT 0 CHECK (quick_bonus >= 0),
  quick_until       TEXT,                             -- HH:MM
  due_time          TEXT,                             -- HH:MM, NULL = end of day
  due_date          TEXT,                             -- one-off jobs only
  miss_penalty      INTEGER NOT NULL DEFAULT 0 CHECK (miss_penalty >= 0),
  requires_approval INTEGER NOT NULL DEFAULT 1,
  category          TEXT,                             -- quests: badge category
  max_takers        INTEGER NOT NULL DEFAULT 1 CHECK (max_takers >= 1),  -- quests
  expires_at        TEXT,                             -- quests
  active_from       TEXT NOT NULL,                    -- deadlines before this moment are never missed
  active            INTEGER NOT NULL DEFAULT 1,
  sort              INTEGER NOT NULL DEFAULT 0,
  day_types         TEXT,                             -- chores only
  from_time         TEXT,                             -- HH:MM, not on the board before then; for a quest only when it is offered anew each day
  saved_job_id      INTEGER REFERENCES saved_jobs(id),  -- the saved job this one came from
  happens           TEXT CHECK (happens IN ('once','each')),  -- nothing to miss: at most once a day, or a tap each time; NULL = a job to do
  CHECK ((kind = 'quest') = (child_id IS NULL)),
  CHECK (kind <> 'quest' OR miss_penalty = 0),        -- a quest never carries a penalty
  CHECK ((kind = 'oneoff') = (due_date IS NOT NULL))
);

CREATE TABLE task_days (                            -- chores, and quests offered anew each day; daily = seven rows
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  weekday INTEGER NOT NULL CHECK (weekday BETWEEN 0 AND 6),
  PRIMARY KEY (task_id, weekday)
);

CREATE TABLE task_options (                         -- a job with choices: the child picks one, and it sets the stars
  id      INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  title   TEXT NOT NULL,
  icon    TEXT,
  points  INTEGER NOT NULL CHECK (points >= 0),
  sort    INTEGER NOT NULL DEFAULT 0,
  active  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE task_extras (                          -- what a child can do on top of a job, such as clearing the plate
  id      INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  title   TEXT NOT NULL,
  icon    TEXT,
  points  INTEGER NOT NULL CHECK (points >= 0),
  sort    INTEGER NOT NULL DEFAULT 0,
  active  INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE quest_claims (
  id          INTEGER PRIMARY KEY,
  quest_id    INTEGER NOT NULL REFERENCES tasks(id),
  child_id    INTEGER NOT NULL REFERENCES children(id),
  claimed_at  TEXT NOT NULL,
  released_at TEXT,                                 -- put back
  on_date     TEXT                                  -- the day, for a quest with task_days
);
CREATE UNIQUE INDEX one_live_claim ON quest_claims(quest_id, child_id, COALESCE(on_date, '')) WHERE released_at IS NULL;

-- Taps, misses, skip days ------------------------------------------------------

CREATE TABLE completions (                          -- one row per accepted tap
  id         INTEGER PRIMARY KEY,
  child_id   INTEGER NOT NULL REFERENCES children(id),
  task_id    INTEGER REFERENCES tasks(id),          -- chore or one-off
  step_id    INTEGER REFERENCES routine_steps(id),
  claim_id   INTEGER REFERENCES quest_claims(id),   -- quest
  on_date    TEXT NOT NULL,
  value      INTEGER NOT NULL CHECK (value >= 0),   -- LOCKED at the tap, with its granted extras
  status     TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
  created_at TEXT NOT NULL,
  decided_at TEXT,
  decided_by TEXT CHECK (decided_by IN ('parent','system')),  -- system: paid at the tap, or the child took it back or picked another choice
  option_id  INTEGER REFERENCES task_options(id),   -- the choice, for a job with choices
  nth        INTEGER NOT NULL DEFAULT 1,            -- counts the taps of a day for a job that is tapped each time it happens
  CHECK ((task_id IS NOT NULL) + (step_id IS NOT NULL) + (claim_id IS NOT NULL) = 1)
);
CREATE TABLE completion_extras (                    -- the extras of one tap
  completion_id INTEGER NOT NULL REFERENCES completions(id),
  extra_id      INTEGER NOT NULL REFERENCES task_extras(id),
  points        INTEGER NOT NULL CHECK (points >= 0),  -- LOCKED at the tap
  granted       INTEGER NOT NULL DEFAULT 1,       -- 0: a parent unticked it
  tapped_at     TEXT NOT NULL,
  PRIMARY KEY (completion_id, extra_id)
);
-- A double tap cannot count twice; a rejected tap leaves room for another.
CREATE UNIQUE INDEX one_task_tap  ON completions(task_id, on_date, nth)      WHERE task_id  IS NOT NULL AND status <> 'rejected';
CREATE UNIQUE INDEX one_step_tap  ON completions(step_id, child_id, on_date) WHERE step_id  IS NOT NULL AND status <> 'rejected';
CREATE UNIQUE INDEX one_claim_tap ON completions(claim_id)                   WHERE claim_id IS NOT NULL AND status <> 'rejected';

CREATE TABLE misses (                               -- every missed chore or one-off, penalty or not
  id          INTEGER PRIMARY KEY,
  task_id     INTEGER NOT NULL REFERENCES tasks(id),
  child_id    INTEGER NOT NULL REFERENCES children(id),
  on_date     TEXT NOT NULL,
  penalty     INTEGER NOT NULL CHECK (penalty >= 0),  -- the task's miss_penalty at that moment
  missed_at   TEXT NOT NULL,
  forgiven_at TEXT,
  UNIQUE (task_id, on_date)                         -- keeps the lazy sweep idempotent
);

CREATE TABLE skip_days (                            -- whole family: sick day, holiday
  on_date    TEXT PRIMARY KEY,
  reason     TEXT,
  created_at TEXT NOT NULL
);

-- Ledger: append-only, the only source of a balance -----------------------------

CREATE TABLE ledger (
  id         INTEGER PRIMARY KEY,
  child_id   INTEGER NOT NULL REFERENCES children(id),
  delta      INTEGER NOT NULL,
  kind       TEXT NOT NULL CHECK (kind IN ('earn','bonus','quest','penalty','reward','adjustment')),
  reason     TEXT NOT NULL,                         -- title at the time, or the parent's reason
  ref_type   TEXT CHECK (ref_type IN ('completion','routine','miss','redemption','ledger')),  -- 'ledger' = undoes that line
  ref_id     INTEGER,
  on_date    TEXT NOT NULL,                         -- local day the stars belong to, not the approval day
  created_at TEXT NOT NULL,
  created_by TEXT NOT NULL CHECK (created_by IN ('child','parent','system')),
  CHECK (delta <> 0 OR ref_type IS 'ledger'),        -- 0 only when an undone award was already spent
  CHECK ((kind = 'adjustment') = (ref_type IS NULL OR ref_type = 'ledger')),
  CHECK ((ref_type IS NULL) = (ref_id IS NULL))
);
-- Nothing posts twice: one entry, and at most one reversal, per thing.
CREATE UNIQUE INDEX ledger_once ON ledger(ref_type, ref_id, child_id, on_date, kind, (delta > 0))
  WHERE ref_type IS NOT NULL;
CREATE INDEX ledger_child_day ON ledger(child_id, on_date);

-- Shop, family goal, badges, settings -------------------------------------------

CREATE TABLE rewards (
  id          INTEGER PRIMARY KEY,
  title       TEXT NOT NULL UNIQUE,                 -- setup.toml matched on it
  icon        TEXT,
  cost        INTEGER NOT NULL CHECK (cost > 0),
  description TEXT,
  big_goal    INTEGER NOT NULL DEFAULT 0,
  active      INTEGER NOT NULL DEFAULT 1,
  sort        INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE redemptions (
  id           INTEGER PRIMARY KEY,
  child_id     INTEGER NOT NULL REFERENCES children(id),
  reward_id    INTEGER NOT NULL REFERENCES rewards(id),
  cost         INTEGER NOT NULL CHECK (cost > 0),   -- LOCKED at the request
  status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','declined')),
  requested_at TEXT NOT NULL,
  decided_at   TEXT,
  note         TEXT
);
CREATE UNIQUE INDEX one_open_request ON redemptions(child_id, reward_id) WHERE status = 'pending';

CREATE TABLE family_goals (                         -- one row per goal and period; several can run at once
  id             INTEGER PRIMARY KEY,
  title          TEXT NOT NULL,
  icon           TEXT,
  target         INTEGER NOT NULL CHECK (target > 0),
  starts_on      TEXT NOT NULL,                     -- first day, included
  ends_on        TEXT NOT NULL,                     -- last day, included
  reward_text    TEXT,
  repeats_weekly INTEGER NOT NULL DEFAULT 0,        -- 1 only on the newest week of a weekly goal
  active         INTEGER NOT NULL DEFAULT 1,
  tiers          TEXT NOT NULL DEFAULT '[]',        -- JSON list of {title, icon, target}: what more stars bring, lowest first
  CHECK (ends_on >= starts_on)
);

CREATE TABLE badges (                               -- counts are derived from approved quests
  id        INTEGER PRIMARY KEY,
  name      TEXT NOT NULL,
  icon      TEXT,
  category  TEXT NOT NULL,
  threshold INTEGER NOT NULL CHECK (threshold > 0)
);

-- Heroes: levels, gear and badges follow from the ledger; only what people choose is kept here.

CREATE TABLE hero_targets (                         -- the stars that make a good day for a child's hero; the newest up to a day counts
  child_id INTEGER NOT NULL REFERENCES children(id),
  from_on  TEXT NOT NULL,
  stars    INTEGER NOT NULL CHECK (stars >= 0),     -- 0: gear never wears out
  PRIMARY KEY (child_id, from_on)
);

CREATE TABLE hero_rests (                           -- sick or away: gear does not wear out on these days
  id       INTEGER PRIMARY KEY,
  child_id INTEGER NOT NULL REFERENCES children(id),
  first_on TEXT NOT NULL,                           -- first day, included
  last_on  TEXT NOT NULL,                           -- last day, included
  CHECK (last_on >= first_on)
);

CREATE TABLE perks (                                -- what a child may do on reaching a level, chosen by the parents
  id     INTEGER PRIMARY KEY,
  title  TEXT NOT NULL,
  icon   TEXT,
  level  INTEGER NOT NULL CHECK (level > 1),
  active INTEGER NOT NULL DEFAULT 1,
  refill INTEGER CHECK (refill >= 0)                -- good days until it is back; 0 = only once, NULL = shares the small pick
);

CREATE TABLE perk_uses (
  id       INTEGER PRIMARY KEY,
  perk_id  INTEGER NOT NULL REFERENCES perks(id),
  child_id INTEGER NOT NULL REFERENCES children(id),
  first    INTEGER NOT NULL DEFAULT 0,              -- 1 = the one for reaching the level, on top of the picks
  given_at TEXT                                     -- empty while a pick waits for a parent
);

CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT);
-- family_name, timezone, week_start (0-6, default 5 = Saturday), pin_hash, currency_name,
-- award_presets (JSON list of {label, delta}), look (JSON, see services/theme.py), weather_look,
-- perk_pick_days (good days until the next small perk, default 7),
-- swept_until (UTC timestamp), secret_key, setup_read (1 once setup.toml or the start page has been used)
