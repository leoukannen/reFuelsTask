"""Command-line entry point: python -m refuels [all|intake|snowflake-setup|upload]

    all (default)     A -> C -> B. If A fails, C and B still run (earlier rows can still be sent);
                      if C fails, B is skipped.
    intake            A: data.gov.uk -> PostgreSQL
    snowflake-setup   C: ensure the Snowflake destination exists
    upload            B: unsent rows -> Snowflake

Every command first waits for PostgreSQL and applies pending Alembic migrations.
Exit code 0 when every step that ran succeeded, 1 otherwise.
"""

from __future__ import annotations

import argparse
import logging
import sys

from refuels import __version__
from refuels.config import LOG_DIR, ConfigError, MissingCredentialsError, PostgresSettings, SnowflakeSettings
from refuels.logging_setup import log_summary, setup_logging

logger = logging.getLogger("refuels")

COMMANDS = ("all", "intake", "snowflake-setup", "upload")


def _snowflake_settings() -> SnowflakeSettings | None:
    try:
        return SnowflakeSettings.from_env()
    except MissingCredentialsError as exc:
        logger.error("%s", exc)
    except ConfigError as exc:
        logger.error("Invalid Snowflake configuration: %s", exc)
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="refuels", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="all", choices=COMMANDS)
    args = parser.parse_args(argv)

    setup_logging(LOG_DIR)
    logger.info("refuels %s: starting '%s'.", __version__, args.command)

    # Imported after logging is configured.
    from refuels.db.engine import make_engine, run_migrations, wait_for_database

    try:
        pg = PostgresSettings.from_env()
        engine = make_engine(pg)
        wait_for_database(engine)
        run_migrations(engine)
    except ConfigError as exc:
        logger.error("Invalid PostgreSQL configuration: %s", exc)
        return 1
    except Exception:
        logger.exception("Could not prepare PostgreSQL (connection or migrations failed).")
        return 1

    ok = True
    summary: list[str] = []
    run_a = args.command in ("all", "intake")
    run_c = args.command in ("all", "snowflake-setup")
    run_b = args.command in ("all", "upload")

    if run_a:
        from refuels.intake.pipeline import run_intake
        logger.info("[A] intake: data.gov.uk -> PostgreSQL")
        try:
            a = run_intake(engine, pg)
        except Exception:
            logger.exception("[A] intake failed.")
            ok = False
            summary.append("intake failed")
        else:
            ok &= a.ok
            summary.append(f"{a.new_rows} new rows added (total rows: {a.total_rows})"
                           + ("" if a.ok else " [intake had errors, see errors.log]"))

    setup_ok = True
    if run_c:
        from refuels.snowflake.setup import run_snowflake_setup
        logger.info("[C] snowflake-setup: checking the Snowflake destination")
        sf = _snowflake_settings()
        if sf is None:
            setup_ok = False
        else:
            try:
                setup_ok = run_snowflake_setup(sf)
            except Exception:
                logger.exception("[C] snowflake-setup failed.")
                setup_ok = False
        ok &= setup_ok

    if run_b:
        from refuels.snowflake.upload import run_upload, write_missing_credentials_report
        if run_c and not setup_ok:
            logger.error("[B] upload skipped: snowflake-setup did not succeed.")
            ok = False
            summary.append("0 rows sent to Snowflake (upload skipped)")
        else:
            logger.info("[B] upload: PostgreSQL -> Snowflake")
            try:
                sf = SnowflakeSettings.from_env()
            except MissingCredentialsError as exc:
                logger.error("%s", exc)
                write_missing_credentials_report(engine, exc)
                ok = False
                summary.append("0 rows sent to Snowflake (credentials not available)")
            except ConfigError as exc:
                logger.error("Invalid Snowflake configuration: %s", exc)
                ok = False
                summary.append("0 rows sent to Snowflake (invalid configuration)")
            else:
                try:
                    b = run_upload(engine, sf)
                except Exception:
                    logger.exception("[B] upload failed; rows not marked as sent will be retried next run.")
                    ok = False
                    summary.append("upload failed")
                else:
                    ok &= b.ok
                    summary.append(f"{b.sent} rows sent to Snowflake (total sent to Snowflake: {b.total_sent})")

    if summary:
        log_summary(logger, f"{args.command}: " + "; ".join(summary) + ("" if ok else " [with errors]"))
    logger.info("Finished '%s' %s.", args.command, "successfully" if ok else "with errors")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
