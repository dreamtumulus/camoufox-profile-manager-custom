-- 赵露思上号系统 邮箱 Worker 的 D1 结构
-- 由 scripts/mail_deploy.py 逐条执行（D1 的 HTTP 接口一次只跑一条语句）

CREATE TABLE IF NOT EXISTS messages (
  id            TEXT PRIMARY KEY,
  received_at   TEXT NOT NULL,
  received_ts   INTEGER NOT NULL,
  recipient     TEXT NOT NULL,
  recipients    TEXT,
  envelope_from TEXT,
  from_addr     TEXT,
  subject       TEXT,
  date          TEXT,
  message_id    TEXT,
  text_body     TEXT,
  html_body     TEXT,
  links         TEXT,
  codes         TEXT,
  snippet       TEXT,
  raw_size      INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_messages_recipient_ts ON messages(recipient, received_ts DESC);

CREATE INDEX IF NOT EXISTS idx_messages_ts ON messages(received_ts DESC);

CREATE INDEX IF NOT EXISTS idx_messages_message_id ON messages(message_id);
