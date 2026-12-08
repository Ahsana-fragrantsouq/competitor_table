"""
Run log (Database v2 design: ops.job_runs)
==========================================
2026-12-08 (user: "Build on production now" - the design's run log, "every scrape, button run and sync with steps
and stats"). One row per run in ops.job_runs: what ran, who / what started it, when it started and finished,
status, counts (stats), the last log lines (steps) and the error.

Runs that are logged:
  RUN 1 on the PC        daily_update.py main()          job 'run1_pc'
  RUN 2 on Render        daily_update.py run2_shop()     job 'run2_shop'      (shop_code = the shop)
  Match / price runs     app.py _ct_worker()             job 'match', 'update_least', 'load_fi', 'load_our_links'
  Automatic prices       app.py auto_apply()             job 'auto_price'

A run that is still 'running' long after it started = it stopped without finishing (PC switched off, crash).

Read it:
  python sql.py "SELECT id, job, shop_code, trigger, status, started_at, finished_at, error FROM ops.job_runs ORDER BY id DESC LIMIT 20"

Never breaks the job that is being logged: when the table is missing or saving fails, it only prints a line.
To switch the run log off: JOB_LOG = False.
"""
import json
import threading
from datetime import datetime, timezone

JOB_LOG = True          # False = nothing is written to ops.job_runs
MAX_STEPS = 300         # log lines kept per run: the first FIRST_STEPS + the newest ones
FIRST_STEPS = 20
SAVE_EVERY = 25         # steps are saved to the database every this many lines (and at the end)
MAX_FAILURES = 3        # after this many failed saves (database unreachable) only the final save is tried
MAX_TEXT = 400          # one log line is cut to this many characters

_local = threading.local()          # the run of THIS thread (daily_update.log() adds its lines to it)
_shop_codes = None                  # competitor.shops codes (shop_code must be one of them)


def _print(msg):
    print(msg, flush=True)


def _first(row):
    """First value of a row, whether the cursor gives tuples or dicts."""
    if row is None:
        return None
    return list(row.values())[0] if isinstance(row, dict) else row[0]


def _json(v):
    return json.dumps(v, default=str)


def current():
    """The run being logged in this thread, or None."""
    return getattr(_local, "job", None)


class Job:
    """One run. Use it like this:
        with job_log.Job("match", trigger="system", shop_code="ng", connect=pg_conn) as job:
            result = do_the_work()
            job.stats.update(result)
    An error inside the block marks the run 'error' (and the error goes on up as before)."""

    def __init__(self, job, trigger="manual", shop_code=None, started_by=None, connect=None, stats=None):
        self.id, self.job, self.connect = None, job, connect
        self.stats = dict(stats or {})
        self.steps, self.dropped, self.unsaved, self.finished = [], 0, 0, False
        self.status = "done"                             # set job.status = 'partial' / 'error' before the end
        self._saving, self.failures = False, 0
        if trigger not in ("manual", "schedule", "webhook", "system"):
            trigger = "system"
        if not JOB_LOG or connect is None:
            return
        try:
            conn = connect()
            try:
                cur = conn.cursor()
                cur.execute("SELECT to_regclass('ops.job_runs') IS NOT NULL")
                if not _first(cur.fetchone()):
                    _print(f"[JOB-LOG] ops.job_runs not found -> run '{job}' not logged")
                    return
                if shop_code and shop_code not in _known_shops(cur):
                    self.stats["shop"] = shop_code          # not a competitor.shops code -> kept in stats only
                    shop_code = None
                cur.execute("INSERT INTO ops.job_runs (job, trigger, shop_code, started_by, stats) "
                            "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                            (job, trigger, shop_code, started_by, _json(self.stats)))
                self.id = _first(cur.fetchone())
                conn.commit()
            finally:
                conn.close()
            _print(f"[JOB-LOG] run {self.id} started: {job}" + (f" ({shop_code})" if shop_code else ""))
        except Exception as ex:
            _print(f"[JOB-LOG] could not log the start of '{job}' ({str(ex)[:150]}) - the job still runs")

    # ---- log lines
    def step(self, text):
        """Add one log line (kept: the first FIRST_STEPS and the newest ones, MAX_STEPS in all)."""
        if self.id is None or self.finished:
            return
        text = str(text).strip()
        if not text:
            return
        self.steps.append({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "text": text[:MAX_TEXT]})
        if len(self.steps) > MAX_STEPS:
            del self.steps[FIRST_STEPS]                  # drop the oldest line after the first ones
            self.dropped += 1
        self.unsaved += 1
        if self.unsaved >= SAVE_EVERY and not self._saving and self.failures < MAX_FAILURES:
            self._save("running")                        # after MAX_FAILURES failed saves: only the final save

    def _save(self, status, error=None):
        if self.id is None or self._saving:
            return                                       # a save is already going on (its connect() logged a line)
        self._saving = True
        try:
            self._write(status, error)
        finally:
            self._saving = False

    def _write(self, status, error):
        steps = list(self.steps)
        if self.dropped:
            steps.insert(FIRST_STEPS, {"at": None, "text": f"... {self.dropped} lines left out ..."})
        try:
            conn = self.connect()
            try:
                conn.cursor().execute(
                    "UPDATE ops.job_runs SET status = %s, stats = %s, steps = %s, error = %s, "
                    "finished_at = CASE WHEN %s = 'running' THEN NULL ELSE now() END WHERE id = %s",
                    (status, _json(self.stats), _json(steps), error, status, self.id))
                conn.commit()
            finally:
                conn.close()
            self.unsaved = 0
        except Exception as ex:
            self.unsaved = 0                             # next try only after another SAVE_EVERY lines
            self.failures += 1
            _print(f"[JOB-LOG] could not save run {self.id} ({str(ex)[:150]})"
                   + (" - no more saves until the end of the run" if self.failures == MAX_FAILURES else ""))

    def finish(self, status="done", stats=None, error=None):
        """End of the run: status 'done', 'partial', 'error' or 'cancelled'."""
        if self.finished:
            return
        if stats:
            self.stats.update(stats if isinstance(stats, dict) else {"result": stats})
        self._save(status, (str(error)[:2000] if error else None))
        self.finished = True
        if self.id is not None:
            _print(f"[JOB-LOG] run {self.id} {status}: {self.job}")

    # ---- with ... as job:
    def __enter__(self):
        self._previous = current()
        _local.job = self
        return self

    def __exit__(self, exc_type, exc, tb):
        _local.job = self._previous
        if exc is not None:
            self.finish("error", error=f"{exc_type.__name__}: {exc}")
        else:
            self.finish(self.status)                     # 'done' unless the caller set job.status
        return False                                     # an error goes on up, as before


def _known_shops(cur):
    global _shop_codes
    if _shop_codes is None:
        cur.execute("SELECT code FROM competitor.shops")
        _shop_codes = {_first(r) for r in cur.fetchall()}
    return _shop_codes
