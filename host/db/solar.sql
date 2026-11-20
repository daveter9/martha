-- Solar panels: prices, settings and the calculation layer (docs/zonnepanelen.md).
--
-- Applied by install.sh on every run, after timescale.sql, so every statement must be
-- idempotent. Jobs are added only when missing; changing a schedule here does not alter
-- an existing job (alter_job by hand). Tables are never dropped; new columns need an
-- ALTER TABLE ... ADD COLUMN IF NOT EXISTS below the CREATE TABLE.
--
-- Data flow:
--   ltss (trigger solar_capture) -> energy_price (day-ahead prices, Nord Pool)
--                                -> solar_setting (helper values, changes only)
--   ltss_1m + ltss + energy_price + solar_setting -> solar_1m (per minute) -> solar_1d
--   solar_1m -> solar_result (battery simulation and surplus table, hourly)
--
-- Units: energy in kWh, money in EUR, prices in EUR/kWh unless the name says otherwise.
-- Days are local days (Europe/Amsterdam).

-- --- Configuration ----------------------------------------------------------------------
-- Entity id per role, written by host/ha/setup_solar.py:
--   import_low, import_normal   P1 counters, electricity used tariff 1 (low) and 2 (normal)
--   export_low, export_normal   P1 counters, electricity delivered tariff 1 and 2
--   tariff                      P1 active tariff ('low' or 'normal')
--   pv_power, pv_total          inverter AC power (W) and total generation (kWh), from Grott
--                               (packages/solar_growatt.yaml); written by setup_solar.py --inverter
CREATE TABLE IF NOT EXISTS solar_entity (
    role      text PRIMARY KEY,
    entity_id text NOT NULL
);

CREATE OR REPLACE FUNCTION solar_entity_id(p_role text) RETURNS text
LANGUAGE sql STABLE AS $$
    SELECT entity_id FROM solar_entity WHERE role = p_role
$$;

-- History of the helpers input_number.solar_* and input_datetime.solar_* (changes only).
-- input_datetime values are stored as epoch seconds (their 'timestamp' attribute).
CREATE TABLE IF NOT EXISTS solar_setting (
    entity_id text             NOT NULL,
    time      timestamptz      NOT NULL,
    value     double precision NOT NULL,
    PRIMARY KEY (entity_id, time)
);

-- Day-ahead prices as Nord Pool publishes them: EUR/MWh, without taxes or supplier markup.
CREATE TABLE IF NOT EXISTS energy_price (
    area          text             NOT NULL,
    start         timestamptz      NOT NULL,
    end_time      timestamptz      NOT NULL,
    price_eur_mwh double precision NOT NULL,
    fetched       timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (area, start)
);

-- --- Capture from LTSS ------------------------------------------------------------------
-- LTSS keeps raw states for 30 days only. This trigger copies what must be kept forever:
-- the prices of sensor.solar_day_ahead_prices (attribute martha_day_ahead, see
-- packages/solar_prices.yaml) and every change of a solar helper. It never fails the
-- insert of LTSS: an error becomes a warning in the database log.
CREATE OR REPLACE FUNCTION solar_capture() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v double precision;
BEGIN
    BEGIN
        IF NEW.attributes ? 'martha_day_ahead' AND jsonb_typeof(NEW.attributes -> 'prices') = 'array' THEN
            INSERT INTO energy_price (area, start, end_time, price_eur_mwh)
            SELECT NEW.attributes ->> 'area', (p ->> 'start')::timestamptz,
                   (p ->> 'end')::timestamptz, (p ->> 'price')::double precision
            FROM jsonb_array_elements(NEW.attributes -> 'prices') AS p
            WHERE ltss_numeric(p ->> 'price') IS NOT NULL
            ON CONFLICT (area, start) DO UPDATE
                SET end_time = EXCLUDED.end_time, price_eur_mwh = EXCLUDED.price_eur_mwh,
                    fetched = now();
        ELSIF NEW.entity_id LIKE 'input\_number.solar\_%' OR NEW.entity_id LIKE 'input\_datetime.solar\_%' THEN
            v := CASE WHEN NEW.entity_id LIKE 'input\_datetime.%'
                      THEN ltss_numeric(NEW.attributes ->> 'timestamp')
                      ELSE ltss_numeric(NEW.state) END;
            IF v IS NOT NULL AND v IS DISTINCT FROM (
                    SELECT value FROM solar_setting
                    WHERE entity_id = NEW.entity_id AND time <= NEW.time
                    ORDER BY time DESC LIMIT 1) THEN
                INSERT INTO solar_setting (entity_id, time, value)
                VALUES (NEW.entity_id, NEW.time, v)
                ON CONFLICT DO NOTHING;
            END IF;
        END IF;
    EXCEPTION WHEN OTHERS THEN
        RAISE WARNING 'solar_capture (%): %', NEW.entity_id, SQLERRM;
    END;
    RETURN NULL;
END $$;
DROP TRIGGER IF EXISTS solar_capture ON ltss;
CREATE TRIGGER solar_capture AFTER INSERT ON ltss
    FOR EACH ROW EXECUTE FUNCTION solar_capture();

-- --- Settings ---------------------------------------------------------------------------
-- Start of the investment (input_datetime.solar_start, a date: local midnight).
CREATE OR REPLACE FUNCTION solar_start() RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    SELECT to_timestamp(value) FROM solar_setting
    WHERE entity_id = 'input_datetime.solar_start'
    ORDER BY time DESC LIMIT 1
$$;

-- End of netting (salderen) in the Netherlands (user's request, 2026-11-16): until then a kWh
-- fed in is credited at the full price of a kWh from the grid, per tariff; from then the
-- feed-in compensation applies. Netting is per year, but in 2026 the feed-in (from 11-11) stays
-- far below the use, so every kWh fed in is netted.
CREATE OR REPLACE FUNCTION solar_netting_end() RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    SELECT '2027-01-01 00:00 Europe/Amsterdam'::timestamptz
$$;

-- Validity ranges of input_number.solar_<key>. The electricity tariffs (solar_tariff_keys)
-- have no history: the value last entered holds for all data (user's request, 2026-11-11);
-- solar_job and heat_job recompute everything when one changes. For the other helpers a
-- value holds from the moment it was set, except the first change at or after the start,
-- which applies from the start.
CREATE OR REPLACE FUNCTION solar_tariff_keys() RETURNS text[]
LANGUAGE sql IMMUTABLE AS $$
    SELECT ARRAY['import_normal', 'import_low', 'feed_in', 'feed_in_cost', 'feed_in_cost_month']
$$;

CREATE OR REPLACE FUNCTION solar_setting_ranges()
RETURNS TABLE (key text, valid_from timestamptz, valid_to timestamptz, value double precision)
LANGUAGE sql STABLE AS $$
    WITH st AS (SELECT solar_start() AS start),
    s AS (
        SELECT entity_id, time, value,
               time = min(time) FILTER (WHERE time >= st.start) OVER (PARTITION BY entity_id)
                   AS first_after_start,
               st.start
        FROM solar_setting, st
        WHERE entity_id LIKE 'input\_number.solar\_%'
    ),
    e AS (
        SELECT entity_id, value, time,
               CASE WHEN first_after_start THEN start ELSE time END AS eff
        FROM s
    )
    SELECT k, valid_from, valid_to, value FROM (
        SELECT substr(entity_id, length('input_number.solar_') + 1) AS k,
               CASE WHEN row_number() OVER w = 1 THEN '-infinity'::timestamptz ELSE eff END AS valid_from,
               lead(eff, 1, 'infinity'::timestamptz) OVER w AS valid_to,
               value
        FROM e
        WINDOW w AS (PARTITION BY entity_id ORDER BY eff, time)
    ) r
    WHERE k <> ALL (solar_tariff_keys())
    UNION ALL
    SELECT substr(entity_id, length('input_number.solar_') + 1),
           '-infinity'::timestamptz, 'infinity'::timestamptz, value
    FROM (SELECT DISTINCT ON (entity_id) entity_id, value
          FROM solar_setting
          WHERE entity_id = ANY (SELECT 'input_number.solar_' || unnest(solar_tariff_keys()))
          ORDER BY entity_id, time DESC) t
$$;

-- Current value of input_number.solar_<key> (NULL if it was never stored).
CREATE OR REPLACE FUNCTION solar_setting_now(p_key text) RETURNS double precision
LANGUAGE sql STABLE AS $$
    SELECT value FROM solar_setting_ranges()
    WHERE key = p_key AND now() >= valid_from AND now() < valid_to
$$;

-- --- Series per minute ------------------------------------------------------------------
-- Use per minute of a counter (kWh) in [p_from, p_to): the reading at the end of the
-- minute minus the one a minute earlier, with the last known reading carried forward
-- (HA only writes on change). A drop (meter replaced) counts as 0. Minutes before the
-- first reading count as 0 too.
CREATE OR REPLACE FUNCTION solar_counter(p_entity text, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (minute timestamptz, delta double precision)
LANGUAGE sql STABLE AS $$
    WITH m AS (
        SELECT generate_series(p_from - INTERVAL '1 minute', p_to - INTERVAL '1 minute',
                               INTERVAL '1 minute') AS t
    ),
    c AS (
        SELECT bucket, value_last FROM ltss_1m
        WHERE entity_id = p_entity
          AND bucket >= p_from - INTERVAL '1 minute' AND bucket < p_to
    ),
    raw AS (
        SELECT m.t,
               CASE WHEN m.t = p_from - INTERVAL '1 minute' AND c.value_last IS NULL
                    THEN (SELECT value_last FROM ltss_1m
                          WHERE entity_id = p_entity AND bucket < p_from - INTERVAL '1 minute'
                          ORDER BY bucket DESC LIMIT 1)
                    ELSE c.value_last END AS v
        FROM m LEFT JOIN c ON c.bucket = m.t
    ),
    grouped AS (SELECT t, v, count(v) OVER (ORDER BY t) AS grp FROM raw),
    filled AS (SELECT t, first_value(v) OVER (PARTITION BY grp ORDER BY t) AS v FROM grouped),
    used AS (SELECT t, greatest(v - lag(v) OVER (ORDER BY t), 0) AS delta FROM filled)
    SELECT t, coalesce(delta, 0) FROM used WHERE t >= p_from
$$;

-- Active tariff per minute ('low' or 'normal'), from the raw states (30 days in ltss).
CREATE OR REPLACE FUNCTION solar_tariff(p_entity text, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (minute timestamptz, tariff text)
LANGUAGE sql STABLE AS $$
    WITH m AS (
        SELECT generate_series(p_from, p_to - INTERVAL '1 minute', INTERVAL '1 minute') AS t
    ),
    c AS (
        SELECT time_bucket(INTERVAL '1 minute', time) AS bucket, last(state, time) AS state
        FROM ltss
        WHERE entity_id = p_entity AND time >= p_from AND time < p_to
          AND state IN ('low', 'normal')
        GROUP BY 1
    ),
    raw AS (
        SELECT m.t,
               CASE WHEN m.t = p_from AND c.state IS NULL
                    THEN (SELECT state FROM ltss
                          WHERE entity_id = p_entity AND time < p_from
                            AND state IN ('low', 'normal')
                          ORDER BY time DESC LIMIT 1)
                    ELSE c.state END AS s
        FROM m LEFT JOIN c ON c.bucket = m.t
    ),
    grouped AS (SELECT t, s, count(s) OVER (ORDER BY t) AS grp FROM raw)
    SELECT t, first_value(s) OVER (PARTITION BY grp ORDER BY t) FROM grouped
$$;

-- Generation per minute (kWh) in [p_from, p_to), from the inverter's AC power (W, every 1 to
-- 5 minutes through Grott) and its total counter (kWh, resolution 0.1 kWh, too coarse per
-- minute). The power is interpolated linearly between two messages at most 15 minutes
-- apart; a longer gap (night, or Grott down) counts as 0 W. Per local day the result is
-- scaled so it matches the counter, with the factor limited to 0.8 .. 1.25 so an outage
-- during the day is not smeared over the other minutes. Minutes before the first power
-- message ever are NULL (generation unknown). No rows when p_power is NULL.
CREATE OR REPLACE FUNCTION solar_pv(p_power text, p_total text, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (minute timestamptz, pv double precision)
LANGUAGE sql STABLE AS $$
    WITH bounds AS (
        SELECT (date_trunc('day', p_from AT TIME ZONE 'Europe/Amsterdam') AT TIME ZONE 'Europe/Amsterdam') AS d_from,
               (SELECT min(bucket) FROM ltss_1m WHERE entity_id = p_power) AS first_sample
        WHERE p_power IS NOT NULL
    ),
    m AS (
        SELECT generate_series(b.d_from - INTERVAL '15 minutes', p_to + INTERVAL '15 minutes',
                               INTERVAL '1 minute') AS t
        FROM bounds b
    ),
    s AS (
        SELECT bucket, value_avg FROM ltss_1m, bounds b
        WHERE entity_id = p_power
          AND bucket >= b.d_from - INTERVAL '15 minutes' AND bucket <= p_to + INTERVAL '15 minutes'
    ),
    raw AS (
        SELECT m.t, s.value_avg AS w, CASE WHEN s.value_avg IS NOT NULL THEN m.t END AS ts
        FROM m LEFT JOIN s ON s.bucket = m.t
    ),
    marks AS (
        SELECT t, w, ts,
               count(ts) OVER (ORDER BY t) AS g_prev,
               count(ts) OVER (ORDER BY t DESC) AS g_next
        FROM raw
    ),
    around AS (
        SELECT t, w,
               first_value(ts) OVER (PARTITION BY g_prev ORDER BY t) AS t_prev,
               first_value(w)  OVER (PARTITION BY g_prev ORDER BY t) AS w_prev,
               first_value(ts) OVER (PARTITION BY g_next ORDER BY t DESC) AS t_next,
               first_value(w)  OVER (PARTITION BY g_next ORDER BY t DESC) AS w_next
        FROM marks
    ),
    power AS (
        SELECT a.t,
               CASE WHEN b.first_sample IS NULL OR a.t < b.first_sample THEN NULL
                    WHEN a.w IS NOT NULL THEN a.w
                    WHEN a.t_prev IS NOT NULL AND a.t_next IS NOT NULL
                         AND a.t_next - a.t_prev <= INTERVAL '15 minutes'
                    THEN a.w_prev + (a.w_next - a.w_prev)
                         * extract(epoch FROM a.t - a.t_prev) / extract(epoch FROM a.t_next - a.t_prev)
                    -- The newest message, while the next one is still on its way.
                    WHEN a.t_prev IS NOT NULL AND a.t_next IS NULL
                         AND a.t - a.t_prev <= INTERVAL '15 minutes' AND a.t_prev > now() - INTERVAL '15 minutes'
                    THEN a.w_prev
                    ELSE 0 END AS w
        FROM around a, bounds b
        WHERE a.t >= b.d_from AND a.t < p_to
    ),
    est AS (
        SELECT t, (t AT TIME ZONE 'Europe/Amsterdam')::date AS day,
               CASE WHEN w IS NOT NULL THEN greatest(w, 0) / 60000 END AS kwh
        FROM power
    ),
    days AS (
        SELECT day, sum(kwh) AS kwh,
               min(t) AS t_first, max(t) + INTERVAL '1 minute' AS t_end
        FROM est GROUP BY day
    ),
    factor AS (
        SELECT d.day,
               CASE WHEN c.delta > 0.05 AND d.kwh > 0.05
                    THEN least(greatest(c.delta / d.kwh, 0.8), 1.25) ELSE 1 END AS f
        FROM days d
        LEFT JOIN LATERAL (
            SELECT (SELECT value_last FROM ltss_1m
                    WHERE entity_id = p_total AND bucket < d.t_end ORDER BY bucket DESC LIMIT 1)
                 - (SELECT value_last FROM ltss_1m
                    WHERE entity_id = p_total AND bucket < d.t_first ORDER BY bucket DESC LIMIT 1) AS delta
        ) c ON TRUE
    )
    SELECT e.t, e.kwh * f.f
    FROM est e JOIN factor f USING (day)
    WHERE e.t >= p_from
$$;

-- --- Per minute -------------------------------------------------------------------------
-- pv, self_use, use_total and saving_self are NULL while the generation is unknown (no
-- inverter roles yet, or before its first message). Prices are those that held in that
-- minute (solar_setting_ranges).
CREATE TABLE IF NOT EXISTS solar_1m (
    minute             timestamptz NOT NULL PRIMARY KEY,
    import_low         double precision NOT NULL,  -- kWh from the grid, tariff 1
    import_normal      double precision NOT NULL,  -- kWh from the grid, tariff 2
    export_low         double precision NOT NULL,  -- kWh to the grid, tariff 1
    export_normal      double precision NOT NULL,  -- kWh to the grid, tariff 2
    tariff             text,                       -- active tariff of the P1 meter
    pv                 double precision,           -- kWh generated
    self_use           double precision,           -- pv - export, >= 0
    use_total          double precision,           -- import + self_use
    day_ahead          double precision,           -- market price, EUR/kWh
    price_import       double precision,           -- contract, EUR/kWh, active tariff
    price_export_net   double precision,           -- feed-in compensation - feed-in cost
    cost_import        double precision,           -- EUR, contract
    revenue_export     double precision,           -- EUR, feed-in compensation
    cost_export        double precision,           -- EUR, feed-in cost per kWh
    saving_self        double precision,           -- EUR, self_use * price_import
    dyn_cost_import    double precision,           -- EUR, as if on a dynamic contract
    dyn_revenue_export double precision            -- EUR, as if on a dynamic contract
);
SELECT create_hypertable('solar_1m', by_range('minute', INTERVAL '7 days'), if_not_exists => TRUE);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM timescaledb_information.hypertables
                   WHERE hypertable_name = 'solar_1m' AND compression_enabled) THEN
        ALTER TABLE solar_1m SET (timescaledb.compress, timescaledb.compress_orderby = 'minute DESC');
    END IF;
END $$;
SELECT add_compression_policy('solar_1m', compress_after => INTERVAL '30 days', if_not_exists => TRUE);

-- --- Per day ----------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS solar_1d (
    day                date PRIMARY KEY,
    minutes            integer NOT NULL,
    pv_minutes         integer NOT NULL,          -- minutes with a known pv value
    import_low         double precision NOT NULL,
    import_normal      double precision NOT NULL,
    export_low         double precision NOT NULL,
    export_normal      double precision NOT NULL,
    pv                 double precision,
    self_use           double precision,
    use_total          double precision,
    cost_import        double precision,
    revenue_export     double precision,
    cost_export        double precision,
    cost_export_fixed  double precision,          -- feed-in cost per month, spread over its days
    saving_self        double precision,
    export_negative    double precision NOT NULL, -- kWh exported while day_ahead < 0
    revenue_negative   double precision,          -- EUR received for those kWh (contract)
    cmp_minutes        integer NOT NULL,          -- minutes with a day-ahead price
    cmp_cost_fixed     double precision,          -- net cost on the contract, those minutes
    cmp_cost_dynamic   double precision           -- net cost on a dynamic contract, same minutes
);
-- EUR, the feed-in at the import price of its minute: what it saves (the table on Zonnepanelen).
ALTER TABLE solar_1d ADD COLUMN IF NOT EXISTS saving_export double precision;

-- (Re)calculate solar_1m for the minutes in [p_from, p_to), never before the start, and
-- the days they touch in solar_1d. Returns the number of minutes written.
CREATE OR REPLACE FUNCTION solar_recompute(p_from timestamptz, p_to timestamptz)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    v_start timestamptz := solar_start();
    v_from  timestamptz := date_trunc('minute', greatest(p_from, v_start));
    v_to    timestamptz := date_trunc('minute', least(p_to, now()));
    n       integer;
BEGIN
    IF v_start IS NULL OR v_from IS NULL OR v_to IS NULL OR v_from >= v_to THEN
        RETURN 0;
    END IF;

    WITH r AS MATERIALIZED (SELECT * FROM solar_setting_ranges()),
    m AS (
        SELECT generate_series(v_from, v_to - INTERVAL '1 minute', INTERVAL '1 minute') AS t
    ),
    base AS (
        SELECT m.t,
               coalesce(il.delta, 0) AS import_low,
               coalesce(inr.delta, 0) AS import_normal,
               coalesce(el.delta, 0) AS export_low,
               coalesce(enr.delta, 0) AS export_normal,
               tf.tariff,
               pv.pv,
               (SELECT CASE WHEN p.end_time > m.t THEN p.price_eur_mwh / 1000 END
                FROM energy_price p
                WHERE p.area = 'NL' AND p.start <= m.t
                ORDER BY p.start DESC LIMIT 1) AS day_ahead,
               (SELECT value FROM r WHERE key = 'import_low' AND m.t >= valid_from AND m.t < valid_to) AS p_low,
               (SELECT value FROM r WHERE key = 'import_normal' AND m.t >= valid_from AND m.t < valid_to) AS p_normal,
               (SELECT value FROM r WHERE key = 'feed_in' AND m.t >= valid_from AND m.t < valid_to) AS p_feed_in,
               coalesce((SELECT value FROM r WHERE key = 'feed_in_cost' AND m.t >= valid_from AND m.t < valid_to), 0) AS p_feed_in_cost,
               (SELECT value FROM r WHERE key = 'dyn_import_markup' AND m.t >= valid_from AND m.t < valid_to) AS dyn_in,
               (SELECT value FROM r WHERE key = 'dyn_feed_in_markup' AND m.t >= valid_from AND m.t < valid_to) AS dyn_out,
               (SELECT value FROM r WHERE key = 'energy_tax' AND m.t >= valid_from AND m.t < valid_to) AS tax,
               (SELECT value FROM r WHERE key = 'vat' AND m.t >= valid_from AND m.t < valid_to) AS vat
        FROM m
        LEFT JOIN solar_counter(solar_entity_id('import_low'), v_from, v_to) il ON il.minute = m.t
        LEFT JOIN solar_counter(solar_entity_id('import_normal'), v_from, v_to) inr ON inr.minute = m.t
        LEFT JOIN solar_counter(solar_entity_id('export_low'), v_from, v_to) el ON el.minute = m.t
        LEFT JOIN solar_counter(solar_entity_id('export_normal'), v_from, v_to) enr ON enr.minute = m.t
        LEFT JOIN solar_tariff(solar_entity_id('tariff'), v_from, v_to) tf ON tf.minute = m.t
        LEFT JOIN solar_pv(solar_entity_id('pv_power'), solar_entity_id('pv_total'), v_from, v_to) pv
            ON pv.minute = m.t
    ),
    calc AS (
        SELECT b.*,
               b.import_low + b.import_normal AS import_kwh,
               b.export_low + b.export_normal AS export_kwh,
               CASE WHEN b.tariff = 'low' THEN b.p_low ELSE b.p_normal END AS price_import,
               coalesce(b.p_feed_in, 0) - coalesce(b.p_feed_in_cost, 0) AS price_export_net,
               1 + coalesce(b.vat, 21) / 100 AS vat_factor,
               -- greatest() ignores NULL, so the unknown case is explicit.
               CASE WHEN b.pv IS NOT NULL
                    THEN greatest(b.pv - (b.export_low + b.export_normal), 0) END AS self_use
        FROM base b
    )
    INSERT INTO solar_1m AS s (
        minute, import_low, import_normal, export_low, export_normal, tariff,
        pv, self_use, use_total, day_ahead, price_import, price_export_net,
        cost_import, revenue_export, cost_export, saving_self,
        dyn_cost_import, dyn_revenue_export)
    SELECT t, import_low, import_normal, export_low, export_normal, tariff,
           pv, self_use, import_kwh + self_use, day_ahead, price_import, price_export_net,
           import_low * p_low + import_normal * p_normal,
           -- Netting until solar_netting_end(): the full import price of the tariff.
           CASE WHEN t < solar_netting_end() THEN export_low * p_low + export_normal * p_normal
                ELSE export_kwh * p_feed_in END,
           export_kwh * p_feed_in_cost,
           self_use * price_import,
           import_kwh * (day_ahead + coalesce(dyn_in, 0) + coalesce(tax, 0)) * vat_factor,
           CASE WHEN t < solar_netting_end()
                THEN export_kwh * (day_ahead + coalesce(dyn_in, 0) + coalesce(tax, 0)) * vat_factor
                ELSE export_kwh * (day_ahead - coalesce(dyn_out, 0)) * vat_factor END
    FROM calc
    ON CONFLICT (minute) DO UPDATE SET
        import_low = EXCLUDED.import_low, import_normal = EXCLUDED.import_normal,
        export_low = EXCLUDED.export_low, export_normal = EXCLUDED.export_normal,
        -- Raw tariff states are gone after 30 days: keep the stored one then.
        tariff = coalesce(EXCLUDED.tariff, s.tariff),
        -- Without inverter data now (e.g. recomputing after the raw states are gone), keep
        -- what was calculated before.
        pv = coalesce(EXCLUDED.pv, s.pv),
        self_use = coalesce(EXCLUDED.self_use, s.self_use),
        use_total = coalesce(EXCLUDED.use_total, s.use_total),
        saving_self = coalesce(EXCLUDED.saving_self, s.saving_self),
        day_ahead = EXCLUDED.day_ahead,
        price_import = CASE WHEN EXCLUDED.tariff IS NULL AND s.tariff IS NOT NULL
                            THEN s.price_import ELSE EXCLUDED.price_import END,
        price_export_net = EXCLUDED.price_export_net,
        cost_import = EXCLUDED.cost_import, revenue_export = EXCLUDED.revenue_export,
        cost_export = EXCLUDED.cost_export,
        dyn_cost_import = EXCLUDED.dyn_cost_import,
        dyn_revenue_export = EXCLUDED.dyn_revenue_export;
    GET DIAGNOSTICS n = ROW_COUNT;

    PERFORM solar_recompute_days((v_from AT TIME ZONE 'Europe/Amsterdam')::date,
                                 ((v_to - INTERVAL '1 minute') AT TIME ZONE 'Europe/Amsterdam')::date);
    RETURN n;
END $$;

-- Rebuild solar_1d for the local days p_first .. p_last from solar_1m.
CREATE OR REPLACE FUNCTION solar_recompute_days(p_first date, p_last date)
RETURNS void
LANGUAGE plpgsql AS $$
BEGIN
    DELETE FROM solar_1d WHERE day BETWEEN p_first AND p_last;
    WITH r AS MATERIALIZED (SELECT * FROM solar_setting_ranges())
    INSERT INTO solar_1d
    SELECT d.day, d.minutes, d.pv_minutes, d.import_low, d.import_normal, d.export_low,
           d.export_normal, d.pv, d.self_use, d.use_total, d.cost_import, d.revenue_export,
           d.cost_export,
           coalesce((SELECT value FROM r
            WHERE key = 'feed_in_cost_month'
              AND (d.day::timestamp AT TIME ZONE 'Europe/Amsterdam') >= valid_from
              AND (d.day::timestamp AT TIME ZONE 'Europe/Amsterdam') < valid_to), 0)
             / extract(day FROM date_trunc('month', d.day) + INTERVAL '1 month' - INTERVAL '1 day'),
           d.saving_self, d.export_negative, d.revenue_negative, d.cmp_minutes,
           d.cmp_cost_fixed, d.cmp_cost_dynamic, d.saving_export
    FROM (
        SELECT (minute AT TIME ZONE 'Europe/Amsterdam')::date AS day,
               count(*) AS minutes,
               count(pv) AS pv_minutes,
               sum(import_low) AS import_low, sum(import_normal) AS import_normal,
               sum(export_low) AS export_low, sum(export_normal) AS export_normal,
               sum(pv) AS pv, sum(self_use) AS self_use, sum(use_total) AS use_total,
               sum(cost_import) AS cost_import, sum(revenue_export) AS revenue_export,
               sum(cost_export) AS cost_export, sum(saving_self) AS saving_self,
               coalesce(sum(export_low + export_normal) FILTER (WHERE day_ahead < 0), 0) AS export_negative,
               sum(revenue_export - cost_export) FILTER (WHERE day_ahead < 0) AS revenue_negative,
               count(day_ahead) AS cmp_minutes,
               sum(cost_import - revenue_export + cost_export) FILTER (WHERE day_ahead IS NOT NULL) AS cmp_cost_fixed,
               sum(dyn_cost_import - dyn_revenue_export) FILTER (WHERE day_ahead IS NOT NULL) AS cmp_cost_dynamic,
               sum((export_low + export_normal) * price_import) AS saving_export
        FROM solar_1m
        WHERE minute >= (p_first::timestamp AT TIME ZONE 'Europe/Amsterdam')
          AND minute < ((p_last + 1)::timestamp AT TIME ZONE 'Europe/Amsterdam')
        GROUP BY 1
    ) d;
END $$;

-- --- Totals (doel 1, 2, 3) ----------------------------------------------------------------
-- Running totals since the start, for the SQL sensors (packages/solar.yaml). HA turns
-- them into long-term statistics, which give the sums per day, week, month and year.
DROP FUNCTION IF EXISTS solar_totals();
CREATE OR REPLACE FUNCTION solar_totals()
RETURNS TABLE (
    self_use double precision, saving_self double precision,
    export double precision, revenue_export double precision, cost_export double precision,
    export_negative double precision, revenue_negative double precision,
    benefit double precision, cost_import double precision,
    cmp_cost_fixed double precision, cmp_cost_dynamic double precision,
    use_house double precision, import double precision)
LANGUAGE sql STABLE AS $$
    SELECT sum(self_use), sum(saving_self),
           sum(export_low + export_normal), coalesce(sum(revenue_export), 0),
           coalesce(sum(cost_export), 0) + coalesce(sum(cost_export_fixed), 0),
           sum(export_negative), coalesce(sum(revenue_negative), 0),
           coalesce(sum(saving_self), 0) + coalesce(sum(revenue_export), 0)
               - coalesce(sum(cost_export), 0) - coalesce(sum(cost_export_fixed), 0),
           sum(cost_import),
           sum(cmp_cost_fixed), sum(cmp_cost_dynamic),
           -- The use of the house wherever it comes from: grid plus solar self-use.
           sum(import_low + import_normal + coalesce(self_use, 0)),
           sum(import_low + import_normal)
    FROM solar_1d
    WHERE day >= (solar_start() AT TIME ZONE 'Europe/Amsterdam')::date
$$;

-- The totals of the days p_first..p_last (NULL: no bound), for the tables per period under
-- 'Sinds 11-11-2026' (user's request, 2026-11-16): netting in 2026, the feed-in compensation
-- from 2027. earned = saving + revenue, as 'Totaal verdiend'.
DROP FUNCTION IF EXISTS solar_period(date, date);
CREATE OR REPLACE FUNCTION solar_period(p_first date, p_last date)
RETURNS TABLE (pv double precision, export double precision, revenue double precision,
               self_use double precision, saving double precision, earned double precision)
LANGUAGE sql STABLE AS $$
    SELECT coalesce(sum(export_low + export_normal), 0) + coalesce(sum(self_use), 0),
           coalesce(sum(export_low + export_normal), 0), coalesce(sum(revenue_export), 0),
           coalesce(sum(self_use), 0), coalesce(sum(saving_self), 0),
           coalesce(sum(saving_self), 0) + coalesce(sum(revenue_export), 0)
    FROM solar_1d
    WHERE day >= (solar_start() AT TIME ZONE 'Europe/Amsterdam')::date
      AND (p_first IS NULL OR day >= p_first) AND (p_last IS NULL OR day <= p_last)
$$;

-- The table on the page Zonnepanelen: generation (= export + self_use), its split to the
-- grid (export) and to the house (self_use), and the saving now, today, this week (from
-- Monday) and this month. Saving = kWh to the house x the import price of that minute
-- (saving_self; user's request, 2026-11-11); revenue = what the feed-in earned. Now: the last power of the inverter (W -> kW; unavailable at night counts as
-- 0) and of the feed-in, at the import price of now. The periods: the sum of the days in
-- solar_1d (lags up to ~5 minutes).
DROP FUNCTION IF EXISTS solar_home();
CREATE OR REPLACE FUNCTION solar_home()
RETURNS TABLE (pv_now double precision, saving_now double precision,
               pv_today double precision, saving_today double precision,
               pv_week double precision, saving_week double precision,
               pv_month double precision, saving_month double precision,
               export_now double precision, self_now double precision,
               export_today double precision, self_today double precision,
               export_week double precision, self_week double precision,
               export_month double precision, self_month double precision,
               revenue_now double precision, revenue_today double precision,
               revenue_week double precision, revenue_month double precision)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    v_day    date := (now() AT TIME ZONE 'Europe/Amsterdam')::date;
    v_week   date := date_trunc('week', now() AT TIME ZONE 'Europe/Amsterdam')::date;
    v_month  date := date_trunc('month', now() AT TIME ZONE 'Europe/Amsterdam')::date;
    -- Entity ids in variables: TimescaleDB evaluates a function in a WHERE on the hypertable
    -- ltss without the search path (see heat_home).
    e_pv     text := solar_entity_id('pv_power');
    e_export text := solar_entity_id('export_power');
    e_tariff text := solar_entity_id('tariff');
    v_pv     double precision;
    v_export double precision;
    v_tariff text;
BEGIN
    v_pv := coalesce((SELECT ltss_numeric(state) FROM ltss WHERE entity_id = e_pv
                      ORDER BY time DESC LIMIT 1), 0) / 1000;
    v_export := coalesce((SELECT ltss_numeric(state) FROM ltss WHERE entity_id = e_export
                          ORDER BY time DESC LIMIT 1), 0);
    v_tariff := (SELECT state FROM ltss WHERE entity_id = e_tariff AND state IN ('low', 'normal')
                 ORDER BY time DESC LIMIT 1);
    saving_now := greatest(v_pv - v_export, 0) * coalesce(solar_setting_now(CASE WHEN v_tariff = 'low' THEN 'import_low'
                                                            ELSE 'import_normal' END), 0);
    -- Earned by the feed-in (user's request, 2026-11-14): now the feed-in power at the
    -- compensation of now (EUR/h), the periods revenue_export of solar_1d.
    -- Until solar_netting_end() the full import price of the tariff of now (netting).
    revenue_now := v_export * coalesce(solar_setting_now(
        CASE WHEN now() >= solar_netting_end() THEN 'feed_in'
             WHEN v_tariff = 'low' THEN 'import_low' ELSE 'import_normal' END), 0);
    IF e_pv IS NOT NULL THEN
        pv_now := v_pv;
        export_now := v_export;
        self_now := greatest(v_pv - v_export, 0);
    END IF;
    WITH d AS (
        SELECT day, pv, coalesce(saving_self, 0) AS saving,
               export_low + export_normal AS export, self_use,
               coalesce(revenue_export, 0) AS revenue
        FROM solar_1d
        WHERE day >= least(v_week, v_month) AND day <= v_day
          AND day >= (solar_start() AT TIME ZONE 'Europe/Amsterdam')::date)
    SELECT sum(pv) FILTER (WHERE day = v_day), coalesce(sum(saving) FILTER (WHERE day = v_day), 0),
           sum(pv) FILTER (WHERE day >= v_week), coalesce(sum(saving) FILTER (WHERE day >= v_week), 0),
           sum(pv) FILTER (WHERE day >= v_month), coalesce(sum(saving) FILTER (WHERE day >= v_month), 0)
           , coalesce(sum(export) FILTER (WHERE day = v_day), 0), sum(self_use) FILTER (WHERE day = v_day),
           coalesce(sum(export) FILTER (WHERE day >= v_week), 0), sum(self_use) FILTER (WHERE day >= v_week),
           coalesce(sum(export) FILTER (WHERE day >= v_month), 0), sum(self_use) FILTER (WHERE day >= v_month),
           coalesce(sum(revenue) FILTER (WHERE day = v_day), 0),
           coalesce(sum(revenue) FILTER (WHERE day >= v_week), 0),
           coalesce(sum(revenue) FILTER (WHERE day >= v_month), 0)
    INTO pv_today, saving_today, pv_week, saving_week, pv_month, saving_month,
         export_today, self_today, export_week, self_week, export_month, self_month,
         revenue_today, revenue_week, revenue_month
    FROM d;
    -- The generation is where it went: to the grid plus to the house, so the split adds up to
    -- 100% (user's request, 2026-11-11). Before the inverter was linked only the feed-in is
    -- known, and pv would miss what went to the grid then.
    pv_now := export_now + self_now;
    pv_today := export_today + coalesce(self_today, 0);
    pv_week := export_week + coalesce(self_week, 0);
    pv_month := export_month + coalesce(self_month, 0);
    RETURN NEXT;
END $$;

-- Self-use and self-sufficiency over the last 365 days, NULL without pv data.
CREATE OR REPLACE FUNCTION solar_self_use_ratio()
RETURNS TABLE (self_use_pct double precision, self_sufficiency_pct double precision, pv_days integer)
LANGUAGE sql STABLE AS $$
    SELECT 100 * sum(self_use) / nullif(sum(pv), 0),
           100 * sum(self_use) / nullif(sum(use_total), 0),
           count(*)::integer
    FROM solar_1d
    WHERE pv_minutes > 0 AND day > current_date - 365
$$;

-- --- Investment ------------------------------------------------------------------------
-- The net investment: the panels plus extra costs minus what came back (subsidy, VAT;
-- user's request, 2026-11-14).
CREATE OR REPLACE FUNCTION solar_invested() RETURNS double precision
LANGUAGE sql STABLE AS $$
    SELECT coalesce(solar_setting_now('investment'), 0) + coalesce(solar_setting_now('extra_costs'), 0)
           - coalesce(solar_setting_now('refund'), 0)
$$;

-- The investment overview under 'Sinds 11-11-2026' (user's request, 2026-11-14): costs, what
-- came back, the net investment, what the panels earned since the start (saving + feed-in,
-- solar_totals().benefit) and what paying off the mortgage with the net investment would
-- have saved: the net investment x the mortgage interest after the tax deduction (gross rate
-- x (1 - deduction)), simple interest over the days since the first day the panels delivered
-- (since: 2026-11-11; the user has the panels since then, solar_start() is earlier).
DROP FUNCTION IF EXISTS solar_investment();
CREATE OR REPLACE FUNCTION solar_investment()
RETURNS TABLE (costs double precision, refund double precision, invested double precision,
               earned double precision, remaining double precision, rate_net double precision,
               interest double precision, difference double precision, since date)
LANGUAGE plpgsql STABLE AS $$
BEGIN
    SELECT min(day) INTO since FROM solar_1d
    WHERE coalesce(pv, 0) > 0 OR export_low + export_normal > 0;
    costs := coalesce(solar_setting_now('investment'), 0) + coalesce(solar_setting_now('extra_costs'), 0);
    refund := coalesce(solar_setting_now('refund'), 0);
    invested := solar_invested();
    SELECT coalesce(t.benefit, 0) INTO earned FROM solar_totals() t;
    earned := coalesce(earned, 0);
    remaining := invested - earned;
    rate_net := coalesce(solar_setting_now('mortgage_rate'), 0)
                * (1 - coalesce(solar_setting_now('mortgage_deduction'), 0) / 100);
    interest := invested * rate_net / 100
                * coalesce(greatest(extract(epoch FROM now() - (since::timestamp AT TIME ZONE 'Europe/Amsterdam'))
                                    / 86400, 0), 0) / 365.25;
    difference := earned - interest;
    RETURN NEXT;
END $$;

-- --- Forecast (doel 5) ------------------------------------------------------------------
-- Cash flow per year, with year 0 the investment. Inputs are the current helper values:
-- the yield is measured once there is a year of pv data, otherwise the expected yield
-- (from the quote); the self-use share is measured after 30 days of pv data, otherwise
-- assumed. Prices grow per year; the panels degrade per year; the inverter is replaced
-- every inverter lifetime before the end.
CREATE OR REPLACE FUNCTION solar_forecast()
RETURNS TABLE (year integer, production double precision, cashflow double precision,
               cumulative double precision, discounted double precision)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    v_inv      double precision := solar_invested();
    v_yield    double precision;
    v_self     double precision;
    v_p_import double precision := coalesce(solar_setting_now('import_normal'), 0);
    v_p_export double precision := coalesce(solar_setting_now('feed_in'), 0)
                                   - coalesce(solar_setting_now('feed_in_cost'), 0);
    v_fixed    double precision := 12 * coalesce(solar_setting_now('feed_in_cost_month'), 0);
    v_g_import double precision := coalesce(solar_setting_now('growth_import'), 0) / 100;
    v_g_export double precision := coalesce(solar_setting_now('growth_feed_in'), 0) / 100;
    v_deg      double precision := coalesce(solar_setting_now('degradation'), 0) / 100;
    v_life     integer := coalesce(solar_setting_now('lifetime_panels'), 25)::integer;
    v_life_inv integer := coalesce(solar_setting_now('lifetime_inverter'), 0)::integer;
    v_repl     double precision := coalesce(solar_setting_now('inverter_replacement'), 0);
    v_rate     double precision := coalesce(solar_setting_now('discount_rate'), 0) / 100;
    v_cum      double precision;
    v_prod     double precision;
    v_cf       double precision;
    v_days     integer;
    v_ratio    double precision;
BEGIN
    SELECT sum(pv), count(*) INTO v_yield, v_days
    FROM solar_1d WHERE pv_minutes > 0 AND day > current_date - 365;
    IF v_days < 365 THEN
        v_yield := coalesce(solar_setting_now('expected_yield'), 0);
    END IF;
    SELECT r.self_use_pct, r.pv_days INTO v_ratio, v_days FROM solar_self_use_ratio() r;
    v_self := CASE WHEN v_days >= 30 AND v_ratio IS NOT NULL THEN v_ratio
                   ELSE coalesce(solar_setting_now('self_use_assumed'), 0) END / 100;

    year := 0; production := 0; cashflow := -v_inv; cumulative := -v_inv; discounted := -v_inv;
    v_cum := -v_inv;
    RETURN NEXT;
    FOR y IN 1 .. v_life LOOP
        v_prod := v_yield * power(1 - v_deg, y - 1);
        v_cf := v_prod * v_self * v_p_import * power(1 + v_g_import, y - 1)
              + v_prod * (1 - v_self) * v_p_export * power(1 + v_g_export, y - 1)
              - v_fixed;
        IF v_life_inv > 0 AND y % v_life_inv = 0 AND y < v_life THEN
            v_cf := v_cf - v_repl;
        END IF;
        v_cum := v_cum + v_cf;
        year := y; production := v_prod; cashflow := v_cf; cumulative := v_cum;
        discounted := v_cf / power(1 + v_rate, y);
        RETURN NEXT;
    END LOOP;
END $$;

-- Net present value at p_rate (fraction per year; default: the discount rate helper).
CREATE OR REPLACE FUNCTION solar_npv(p_rate double precision DEFAULT NULL)
RETURNS double precision
LANGUAGE sql STABLE AS $$
    SELECT sum(cashflow / power(1 + coalesce(p_rate, coalesce(solar_setting_now('discount_rate'), 0) / 100), year))
    FROM solar_forecast()
$$;

-- Internal rate of return (fraction per year) by bisection; NULL if there is no root
-- between -90% and +100%.
CREATE OR REPLACE FUNCTION solar_irr()
RETURNS double precision
LANGUAGE plpgsql STABLE AS $$
DECLARE
    lo double precision := -0.9;
    hi double precision := 1.0;
    mid double precision;
    f_lo double precision;
    f_mid double precision;
    flows double precision[];
BEGIN
    SELECT array_agg(cashflow ORDER BY year) INTO flows FROM solar_forecast();
    f_lo := solar_irr_npv(flows, lo);
    IF f_lo * solar_irr_npv(flows, hi) > 0 THEN
        RETURN NULL;
    END IF;
    FOR i IN 1 .. 100 LOOP
        mid := (lo + hi) / 2;
        f_mid := solar_irr_npv(flows, mid);
        IF abs(f_mid) < 1e-6 THEN EXIT; END IF;
        IF f_lo * f_mid < 0 THEN hi := mid; ELSE lo := mid; f_lo := f_mid; END IF;
    END LOOP;
    RETURN mid;
END $$;

CREATE OR REPLACE FUNCTION solar_irr_npv(flows double precision[], rate double precision)
RETURNS double precision
LANGUAGE sql IMMUTABLE AS $$
    SELECT sum(f / power(1 + rate, i - 1)) FROM unnest(flows) WITH ORDINALITY AS u(f, i)
$$;

-- Payback time in years from the forecast (interpolated within the year), NULL if the
-- investment is not earned back within the lifetime of the panels.
CREATE OR REPLACE FUNCTION solar_payback_years()
RETURNS double precision
LANGUAGE sql STABLE AS $$
    SELECT (f.year - 1) + (-prev.cumulative) / nullif(f.cashflow, 0)
    FROM solar_forecast() f
    JOIN solar_forecast() prev ON prev.year = f.year - 1
    WHERE prev.cumulative < 0 AND f.cumulative >= 0
    ORDER BY f.year LIMIT 1
$$;

-- --- Investment so far (doel 3) ---------------------------------------------------------
-- invested: investment + extra costs. earned: net benefit since the start (solar_totals).
-- break_even: the day the cumulative benefit reached the investment; before that, an
-- estimate from the forecast (start + payback years). estimated says which one it is.
CREATE OR REPLACE FUNCTION solar_payback()
RETURNS TABLE (invested double precision, earned double precision, ratio_pct double precision,
               break_even date, estimated boolean)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    v_years double precision;
BEGIN
    invested := solar_invested();
    SELECT t.benefit INTO earned FROM solar_totals() t;
    earned := coalesce(earned, 0);
    ratio_pct := 100 * earned / nullif(invested, 0);
    SELECT c.day INTO break_even
    FROM (SELECT day, sum(coalesce(saving_self, 0) + coalesce(revenue_export, 0)
                          - coalesce(cost_export, 0) - coalesce(cost_export_fixed, 0))
                      OVER (ORDER BY day) AS cum
          FROM solar_1d
          WHERE day >= (solar_start() AT TIME ZONE 'Europe/Amsterdam')::date) c
    WHERE invested > 0 AND c.cum >= invested
    ORDER BY c.day LIMIT 1;
    estimated := break_even IS NULL;
    IF estimated THEN
        v_years := solar_payback_years();
        IF v_years IS NOT NULL THEN
            break_even := ((solar_start() AT TIME ZONE 'Europe/Amsterdam')
                           + make_interval(days => round(v_years * 365.25)::integer))::date;
        END IF;
    END IF;
    RETURN NEXT;
END $$;

-- --- Battery simulation and surplus (doel 4) --------------------------------------------
-- A battery that charges from what would go to the grid and discharges instead of buying,
-- minute by minute over [p_from, p_to). p_eff_charge is the share of a charged kWh that
-- ends up in the battery, p_eff_discharge the share of the battery's kWh that reaches the
-- house (user's request, 2026-11-14: set separately; before one round trip split evenly).
-- saving = avoided purchase - feed-in compensation given up.
DROP FUNCTION IF EXISTS solar_simulate_battery(double precision, double precision,
    double precision, timestamptz, timestamptz);
CREATE OR REPLACE FUNCTION solar_simulate_battery(
    p_capacity double precision, p_power double precision, p_eff_charge double precision,
    p_eff_discharge double precision, p_from timestamptz, p_to timestamptz)
RETURNS TABLE (saving double precision, charged double precision, discharged double precision,
               cycles double precision, days double precision)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    eta_c double precision := greatest(least(p_eff_charge, 1), 0.01);
    eta_d double precision := greatest(least(p_eff_discharge, 1), 0.01);
    step  double precision := p_power / 60;   -- kWh per minute
    soc   double precision := 0;
    c     double precision;
    d     double precision;
    -- The strategy, as in solar_battery_recompute.
    shaving  boolean := solar_battery_setting('battery_strategy', 0) = 1;
    floor_kwh double precision :=
              greatest(solar_battery_setting('battery_shaving_power', 500), 0) / 60000;
    band_hi  double precision := solar_battery_setting('battery_shaving_fifo_from', 90) / 100;
    band_lo  double precision := solar_battery_setting('battery_shaving_fifo_to', 50) / 100;
    band     boolean := false;
    rec   record;
BEGIN
    saving := 0; charged := 0; discharged := 0;
    SELECT count(*) / 1440.0 INTO days FROM solar_1m WHERE minute >= p_from AND minute < p_to;
    FOR rec IN
        SELECT export_low + export_normal AS export_kwh, import_low + import_normal AS import_kwh,
               coalesce(price_import, 0) AS p_in, coalesce(price_export_net, 0) AS p_out
        FROM solar_1m WHERE minute >= p_from AND minute < p_to ORDER BY minute
    LOOP
        c := least(rec.export_kwh, step, (p_capacity - soc) / eta_c);
        soc := soc + c * eta_c;
        IF shaving THEN
            IF soc >= band_hi * p_capacity - 1e-9 THEN
                band := true;
            ELSIF soc <= band_lo * p_capacity + 1e-9 THEN
                band := false;
            END IF;
        END IF;
        d := least(CASE WHEN shaving AND NOT band THEN greatest(rec.import_kwh - floor_kwh, 0)
                        ELSE rec.import_kwh END, step, soc * eta_d);
        soc := soc - d / eta_d;
        charged := charged + c;
        discharged := discharged + d;
        saving := saving + d * rec.p_in - c * rec.p_out;
    END LOOP;
    cycles := charged / nullif(p_capacity, 0);
    RETURN NEXT;
END $$;

-- The same battery hour by hour, for the graphs on the page Batterij (user's request,
-- 2026-11-13): charged and discharged (kWh), the charge level (kWh: mean, min and max of
-- the minutes), and what would still come from and go to the grid with the battery.
-- With the current settings over all data since solar_battery_start(), as if the battery
-- had always been there; only whole hours. host/ha/battery.py recomputes it and puts it in
-- HA as external statistics.
CREATE TABLE IF NOT EXISTS solar_battery_1h (
    hour        timestamptz PRIMARY KEY,
    charged     double precision NOT NULL,
    discharged  double precision NOT NULL,
    level_mean  double precision NOT NULL,
    level_min   double precision NOT NULL,
    level_max   double precision NOT NULL
);
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS import_after double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS export_after double precision;
-- EUR: the discharged kWh at the import price of their minute (what they would have cost
-- from the grid), for Besparing on the page Batterij (user's request, 2026-11-13).
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS discharged_value double precision;
-- EUR: the charged kWh at the net feed-in compensation of their minute (price_export_net),
-- the income given up by charging instead of feeding in (user's request, 2026-11-14).
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS charged_value double precision;
-- kWh lost in the conversion (inverters): charged minus what reached the battery, plus what
-- left the battery minus what reached the house (user's request, 2026-11-14).
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS loss double precision;
-- EUR: what still comes from the grid with the battery, at the import price of its minute, and
-- the wear of the battery: kWh into the battery (after the charging loss) / capacity = cycles,
-- times the purchase price / the number of cycles it lasts (user's request, 2026-11-17: the
-- costs next to the title of Levering met batterij). Same cycle as the sensor Batterij cycli.
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS import_after_value double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS wear double precision;
-- W from the grid per minute, without and with the battery: mean, min and max of the minutes
-- of the hour, for the graph Piekvermogen uit het net (user's request, 2026-11-20: to see how
-- Shaving damps the power from the grid).
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS grid_w_mean double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS grid_w_min double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS grid_w_max double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS grid_after_w_mean double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS grid_after_w_min double precision;
ALTER TABLE solar_battery_1h ADD COLUMN IF NOT EXISTS grid_after_w_max double precision;

-- The battery starts on the day the panels began to deliver (user's request, 2026-11-13):
-- before that nothing went to the grid, so it would only stand empty.
CREATE OR REPLACE FUNCTION solar_battery_start() RETURNS timestamptz
LANGUAGE sql STABLE AS $$
    SELECT greatest(solar_start(), TIMESTAMP '2026-11-11 00:00' AT TIME ZONE 'Europe/Amsterdam')
$$;

-- The battery settings that count: saved with the button Opslaan en herberekenen on the page
-- Batterij (user's request, 2026-11-14), not the helpers as they are being edited.
-- host/ha/battery.py writes them; key = the helper key (battery_capacity, ...).
CREATE TABLE IF NOT EXISTS solar_battery_saved (
    key   text PRIMARY KEY,
    value double precision NOT NULL,
    saved timestamptz NOT NULL DEFAULT now()
);

CREATE OR REPLACE FUNCTION solar_battery_setting(p_key text, p_default double precision)
RETURNS double precision
LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT value FROM solar_battery_saved WHERE key = p_key), p_default)
$$;

CREATE OR REPLACE FUNCTION solar_battery_recompute() RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    cap   double precision := greatest(solar_battery_setting('battery_capacity', 0), 0);
    eta_c double precision := greatest(least(
              solar_battery_setting('battery_charge_efficiency', 95) / 100, 1), 0.01);
    eta_d double precision := greatest(least(
              solar_battery_setting('battery_discharge_efficiency', 95) / 100, 1), 0.01);
    step  double precision := greatest(solar_battery_setting('battery_power', 0), 0) / 60;
    -- EUR per kWh into the battery: the purchase price spread over its cycles.
    wear_kwh double precision := coalesce(greatest(solar_battery_setting('battery_price', 2500), 0)
              / nullif(cap * greatest(solar_battery_setting('battery_cycles', 6000), 1), 0), 0);
    -- The strategy (user's request, 2026-11-20), chosen with the buttons FIFO and Shaving on
    -- the page Batterij (battery_strategy 0 or 1). FIFO discharges all the house would take
    -- from the grid. Shaving only the part above battery_shaving_power (W), so the grid still
    -- delivers up to that power; but when the battery is battery_shaving_fifo_from % full it
    -- discharges as FIFO until it is down to battery_shaving_fifo_to %.
    shaving  boolean := solar_battery_setting('battery_strategy', 0) = 1;
    floor_kwh double precision :=   -- kWh per minute at that power
              greatest(solar_battery_setting('battery_shaving_power', 500), 0) / 60000;
    band_hi  double precision := solar_battery_setting('battery_shaving_fifo_from', 90) / 100;
    band_lo  double precision := solar_battery_setting('battery_shaving_fifo_to', 50) / 100;
    band     boolean := false;      -- discharging as FIFO, between the two percentages
    soc   double precision := 0;
    c     double precision;
    d     double precision;
    h     timestamptz;
    n     integer := 0;
    a_c double precision; a_d double precision; a_sum double precision;
    a_min double precision; a_max double precision; a_n integer;
    a_in double precision; a_out double precision; a_v double precision;
    a_cv double precision; a_l double precision; a_iv double precision;
    a_w double precision;
    a_g double precision; a_gmin double precision; a_gmax double precision;
    a_amin double precision; a_amax double precision;
    rec   record;
BEGIN
    DELETE FROM solar_battery_1h;
    FOR rec IN
        SELECT minute, export_low + export_normal AS export_kwh,
               import_low + import_normal AS import_kwh, coalesce(price_import, 0) AS p_in,
               coalesce(price_export_net, 0) AS p_out
        FROM solar_1m
        WHERE minute >= solar_battery_start() AND minute < date_trunc('hour', now())
        ORDER BY minute
    LOOP
        IF h IS DISTINCT FROM date_trunc('hour', rec.minute) THEN
            IF h IS NOT NULL THEN
                INSERT INTO solar_battery_1h (hour, charged, discharged, level_mean, level_min,
                                              level_max, import_after, export_after,
                                              discharged_value, charged_value, loss,
                                              import_after_value, wear, grid_w_mean,
                                              grid_w_min, grid_w_max, grid_after_w_mean,
                                              grid_after_w_min, grid_after_w_max)
                VALUES (h, a_c, a_d, a_sum / a_n, a_min, a_max, a_in, a_out, a_v, a_cv, a_l,
                        a_iv, a_w, a_g * 60000 / a_n, a_gmin, a_gmax, a_in * 60000 / a_n,
                        a_amin, a_amax);
                n := n + 1;
            END IF;
            h := date_trunc('hour', rec.minute);
            a_c := 0; a_d := 0; a_sum := 0; a_n := 0; a_min := soc; a_max := soc;
            a_in := 0; a_out := 0; a_v := 0; a_cv := 0; a_l := 0; a_iv := 0; a_w := 0;
            a_g := 0; a_gmin := NULL; a_gmax := NULL; a_amin := NULL; a_amax := NULL;
        END IF;
        c := least(rec.export_kwh, step, (cap - soc) / eta_c);
        soc := soc + c * eta_c;
        IF shaving THEN
            IF soc >= band_hi * cap - 1e-9 THEN
                band := true;
            ELSIF soc <= band_lo * cap + 1e-9 THEN
                band := false;
            END IF;
        END IF;
        d := least(CASE WHEN shaving AND NOT band THEN greatest(rec.import_kwh - floor_kwh, 0)
                        ELSE rec.import_kwh END, step, soc * eta_d);
        soc := soc - d / eta_d;
        a_c := a_c + c; a_d := a_d + d; a_sum := a_sum + soc; a_n := a_n + 1;
        a_in := a_in + rec.import_kwh - d; a_out := a_out + rec.export_kwh - c;
        a_v := a_v + d * rec.p_in;
        a_cv := a_cv + c * rec.p_out;
        a_iv := a_iv + (rec.import_kwh - d) * rec.p_in;
        -- Cycles x the price of a cycle (user's request, 2026-11-17; before, only the
        -- charging counted): half a cycle per capacity in, half per capacity out, as in the
        -- graph Cycli per uur (battery.CYCLES); in total the same as before.
        a_w := a_w + (c * eta_c + d / eta_d) / 2 * wear_kwh;
        a_l := a_l + c * (1 - eta_c) + d * (1 / eta_d - 1);
        a_min := least(a_min, soc); a_max := greatest(a_max, soc);
        -- The power of the minute in W (least and greatest skip the NULL of the first).
        a_g := a_g + rec.import_kwh;
        a_gmin := least(a_gmin, rec.import_kwh * 60000);
        a_gmax := greatest(a_gmax, rec.import_kwh * 60000);
        a_amin := least(a_amin, (rec.import_kwh - d) * 60000);
        a_amax := greatest(a_amax, (rec.import_kwh - d) * 60000);
    END LOOP;
    IF h IS NOT NULL THEN
        INSERT INTO solar_battery_1h (hour, charged, discharged, level_mean, level_min,
                                      level_max, import_after, export_after, discharged_value,
                                      charged_value, loss, import_after_value, wear,
                                      grid_w_mean, grid_w_min, grid_w_max, grid_after_w_mean,
                                      grid_after_w_min, grid_after_w_max)
        VALUES (h, a_c, a_d, a_sum / a_n, a_min, a_max, a_in, a_out, a_v, a_cv, a_l, a_iv, a_w,
                a_g * 60000 / a_n, a_gmin, a_gmax, a_in * 60000 / a_n, a_amin, a_amax);
        n := n + 1;
    END IF;
    RETURN n;
END $$;

-- Results that are too heavy to compute on every poll of a SQL sensor (every 30 s).
CREATE TABLE IF NOT EXISTS solar_result (
    key     text PRIMARY KEY,
    value   double precision,
    detail  text,
    updated timestamptz NOT NULL DEFAULT now()
);

-- Fills solar_result: the battery simulation over the last 365 days (per year), and the
-- average surplus and purchase per hour of the day over the last 30 days (markdown; kWh
-- per hour, averaged over the days with data).
CREATE OR REPLACE FUNCTION solar_results() RETURNS void
LANGUAGE plpgsql AS $$
DECLARE
    v_from timestamptz := greatest(now() - INTERVAL '365 days', solar_start());
    b      record;
    v_table text;
BEGIN
    IF v_from IS NULL THEN
        RETURN;
    END IF;
    SELECT * INTO b FROM solar_simulate_battery(
        solar_battery_setting('battery_capacity', 0),
        solar_battery_setting('battery_power', 0),
        solar_battery_setting('battery_charge_efficiency', 95) / 100,
        solar_battery_setting('battery_discharge_efficiency', 95) / 100,
        v_from, now());
    INSERT INTO solar_result (key, value, detail, updated)
    VALUES ('battery_saving_per_year',
            CASE WHEN b.days > 0 THEN b.saving * 365 / b.days END,
            format('Over %s dagen: besparing %s EUR, geladen %s kWh, ontladen %s kWh, %s cycli.',
                   round(b.days::numeric, 1), round(b.saving::numeric, 2),
                   round(b.charged::numeric, 1), round(b.discharged::numeric, 1),
                   round(coalesce(b.cycles, 0)::numeric, 1)),
            now())
    ON CONFLICT (key) DO UPDATE
        SET value = EXCLUDED.value, detail = EXCLUDED.detail, updated = EXCLUDED.updated;

    SELECT string_agg(format('| %s:00 | %s | %s | %s |', lpad(h::text, 2, '0'),
                             to_char(coalesce(e, 0), 'FM0.000'), to_char(coalesce(i, 0), 'FM0.000'),
                             coalesce(to_char(p, 'FM0.000'), '–')),
                      E'\n' ORDER BY h)
    INTO v_table
    FROM (
        SELECT extract(hour FROM minute AT TIME ZONE 'Europe/Amsterdam')::integer AS h,
               sum(export_low + export_normal) / (count(*) / 60.0) AS e,
               sum(import_low + import_normal) / (count(*) / 60.0) AS i,
               avg(day_ahead) AS p
        FROM solar_1m
        WHERE minute >= greatest(now() - INTERVAL '30 days', solar_start())
        GROUP BY 1
    ) hours;
    INSERT INTO solar_result (key, value, detail, updated)
    VALUES ('surplus_per_hour', NULL,
            E'| Uur | Overschot (kWh) | Inkoop (kWh) | Day-ahead (€/kWh) |\n|---|---|---|---|\n'
                || coalesce(v_table, ''),
            now())
    ON CONFLICT (key) DO UPDATE
        SET detail = EXCLUDED.detail, updated = EXCLUDED.updated;
END $$;

-- --- Day-ahead prices still missing -------------------------------------------------------
-- Local days in the last 31 days (and tomorrow, once Nord Pool has published it around
-- 13:00) without a full set of prices. The automation in packages/solar_prices.yaml fetches
-- them; Nord Pool answers with 15-minute prices.
CREATE OR REPLACE FUNCTION solar_price_missing_dates(p_area text)
RETURNS SETOF date
LANGUAGE sql STABLE AS $$
    WITH days AS (
        SELECT d::date AS day
        FROM generate_series((now() AT TIME ZONE 'Europe/Amsterdam')::date - 31,
                             (now() AT TIME ZONE 'Europe/Amsterdam')::date
                             + CASE WHEN (now() AT TIME ZONE 'Europe/Amsterdam')::time >= TIME '13:30'
                                    THEN 1 ELSE 0 END,
                             INTERVAL '1 day') AS d
    )
    SELECT day FROM days
    WHERE (SELECT coalesce(sum(extract(epoch FROM least(p.end_time, de.e) - greatest(p.start, de.s))), 0)
           FROM (SELECT day::timestamp AT TIME ZONE 'Europe/Amsterdam' AS s,
                        (day + 1)::timestamp AT TIME ZONE 'Europe/Amsterdam' AS e) de,
                energy_price p
           WHERE p.area = p_area AND p.start < de.e AND p.end_time > de.s)
          < extract(epoch FROM ((day + 1)::timestamp AT TIME ZONE 'Europe/Amsterdam')
                              - (day::timestamp AT TIME ZONE 'Europe/Amsterdam'))
    ORDER BY day
$$;

-- --- Jobs -------------------------------------------------------------------------------
-- Every 5 minutes: the minutes since the last run, and always from the local midnight before
-- the last 6 hours, so late states (LTSS, ltss_1m refresh), new prices and the daily scaling
-- of the generation (solar_pv) are counted.
CREATE OR REPLACE PROCEDURE solar_job(job_id integer, config jsonb)
LANGUAGE plpgsql AS $$
DECLARE
    v_last timestamptz;
    v_day  timestamptz := date_trunc('day', (now() - INTERVAL '6 hours') AT TIME ZONE 'Europe/Amsterdam')
                          AT TIME ZONE 'Europe/Amsterdam';
    -- The last change of an electricity tariff: they hold for all data, so a change means
    -- recomputing everything since the start.
    v_new  double precision := extract(epoch FROM (
               SELECT max(time) FROM solar_setting
               WHERE entity_id = ANY (SELECT 'input_number.solar_' || unnest(solar_tariff_keys()))));
    v_seen double precision := (SELECT value FROM solar_result WHERE key = 'tariffs_seen');
BEGIN
    SELECT max(minute) INTO v_last FROM solar_1m;
    IF v_last IS NOT NULL AND v_new IS DISTINCT FROM v_seen THEN
        v_last := NULL;
    END IF;
    PERFORM solar_recompute(CASE WHEN v_last IS NULL THEN solar_start()
                                 ELSE least(v_day, v_last + INTERVAL '1 minute') END,
                            now());
    INSERT INTO solar_result (key, value, detail, updated)
    VALUES ('tariffs_seen', v_new, 'Laatste tariefwijziging verwerkt (epoch); intern.', now())
    ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated = EXCLUDED.updated;
END $$;

CREATE OR REPLACE PROCEDURE solar_results_job(job_id integer, config jsonb)
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM solar_results();
END $$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM timescaledb_information.jobs WHERE proc_name = 'solar_job') THEN
        PERFORM add_job('solar_job', INTERVAL '5 minutes');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM timescaledb_information.jobs WHERE proc_name = 'solar_results_job') THEN
        PERFORM add_job('solar_results_job', INTERVAL '1 hour');
    END IF;
END $$;
