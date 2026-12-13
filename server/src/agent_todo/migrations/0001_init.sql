-- Agent Todo initial schema.

CREATE TABLE lists (
    id            text PRIMARY KEY CHECK (id ~ '^[a-z]+-[a-z]+-[a-z]+$'),
    title         text NOT NULL CHECK (length(title) BETWEEN 1 AND 500),
    description   text NOT NULL DEFAULT '' CHECK (length(description) <= 20000),
    version       integer NOT NULL DEFAULT 1,      -- bumped on any change to the list or its tasks
    next_task_num integer NOT NULL DEFAULT 1,      -- per-list task number allocator
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    created_by    text NOT NULL DEFAULT 'anonymous',
    archived_at   timestamptz                      -- soft delete
);
CREATE INDEX lists_updated_idx ON lists (updated_at DESC) WHERE archived_at IS NULL;

CREATE TABLE tasks (
    list_id    text    NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    num        integer NOT NULL,                   -- stable short handle (#7), never reused
    position   integer NOT NULL,                   -- display order, 0..n-1
    task       text    NOT NULL CHECK (length(task) BETWEEN 1 AND 2000),
    status     text    NOT NULL DEFAULT 'todo'
               CHECK (status IN ('todo', 'in_progress', 'blocked', 'done')),
    owner      text    NOT NULL DEFAULT '' CHECK (length(owner) <= 200),
    area       text    NOT NULL DEFAULT '' CHECK (length(area) <= 200),
    notes      text    NOT NULL DEFAULT '' CHECK (length(notes) <= 20000),
    version    integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    updated_by text    NOT NULL DEFAULT 'anonymous',
    PRIMARY KEY (list_id, num),
    CONSTRAINT tasks_position_uniq UNIQUE (list_id, position) DEFERRABLE INITIALLY DEFERRED
);
CREATE INDEX tasks_list_status_idx ON tasks (list_id, status);

CREATE TABLE activity (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    list_id      text NOT NULL REFERENCES lists(id) ON DELETE CASCADE,
    task_num     integer,                          -- null = list-level event
    actor        text NOT NULL,
    client_ip    inet,
    action       text NOT NULL,
    changes      jsonb NOT NULL DEFAULT '{}'::jsonb,
    list_version integer NOT NULL,
    at           timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX activity_list_idx ON activity (list_id, id DESC);
