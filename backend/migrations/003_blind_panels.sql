-- 盲测挑谐波阶数：候选登记、留出潮次登记、揭晓与全局已公开潮次。
CREATE TABLE blind_panels (
    id uuid PRIMARY KEY,
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    created_by uuid NOT NULL REFERENCES users(id),
    request_key text,
    candidates integer[] NOT NULL CHECK (array_ndims(candidates) = 1 AND array_length(candidates, 1) BETWEEN 2 AND 6),
    holdout_ids text[] NOT NULL CHECK (array_ndims(holdout_ids) = 1 AND array_length(holdout_ids, 1) >= 1),
    state text NOT NULL DEFAULT 'sealed' CHECK (state IN ('sealed','revealed','suspended')),
    result jsonb,
    holdout_remaining integer,
    suspended_reason text,
    revealed_by uuid REFERENCES users(id),
    revealed_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (created_by, request_key),
    CHECK (
        (state = 'sealed' AND result IS NULL AND revealed_at IS NULL
            AND revealed_by IS NULL AND suspended_reason IS NULL AND holdout_remaining IS NULL)
        OR (state = 'suspended' AND result IS NULL AND revealed_at IS NULL
            AND revealed_by IS NULL AND suspended_reason IS NOT NULL AND holdout_remaining IS NOT NULL)
        OR (state = 'revealed' AND result IS NOT NULL AND revealed_at IS NOT NULL
            AND revealed_by IS NOT NULL AND suspended_reason IS NULL AND holdout_remaining IS NOT NULL)
    )
);
CREATE TABLE blind_burned_tides (
    tide_id text PRIMARY KEY,
    source text NOT NULL CHECK (source IN ('panel_reveal','run_release')),
    panel_id uuid REFERENCES blind_panels(id),
    run_id uuid REFERENCES runs(id),
    burned_at timestamptz NOT NULL DEFAULT now(),
    CHECK (
        (source = 'panel_reveal' AND panel_id IS NOT NULL AND run_id IS NULL)
        OR (source = 'run_release' AND run_id IS NOT NULL AND panel_id IS NULL)
    )
);
CREATE INDEX blind_panels_recent ON blind_panels (created_at DESC, id DESC);
CREATE INDEX blind_panels_dataset ON blind_panels (dataset_id, created_at DESC);
