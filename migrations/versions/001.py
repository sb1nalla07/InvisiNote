from alembic import op

revision = "001"
down_revision = None


def upgrade():
    op.execute("""
 CREATE TABLE chats (
   owner bigint PRIMARY KEY, zone text, ai boolean NOT NULL DEFAULT false,
   flow jsonb NOT NULL DEFAULT '{}', last_msg bigint NOT NULL DEFAULT 0
 );
 CREATE TABLE tasks (
   id uuid PRIMARY KEY, owner bigint NOT NULL REFERENCES chats(owner),
   title text NOT NULL, step text NOT NULL, source text NOT NULL,
   wanted date NOT NULL, zone text NOT NULL, started boolean NOT NULL DEFAULT false,
   done boolean NOT NULL DEFAULT false, version integer NOT NULL DEFAULT 1,
   created timestamptz NOT NULL DEFAULT now()
 );
 CREATE INDEX active_tasks ON tasks(owner,created) WHERE NOT done;
 CREATE TABLE alarms (
   task uuid PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
   due timestamptz NOT NULL, state text NOT NULL CHECK(state IN
   ('waiting','sending','sent','off','unknown'))
 );
 CREATE INDEX due_alarms ON alarms(due) WHERE state='waiting';
 """)


def downgrade():
    op.execute("DROP TABLE alarms,tasks,chats")
