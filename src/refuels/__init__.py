"""ReFuels operator licence pipeline.

Scripts (see README, section 2):
    A  intake           data.gov.uk -> PostgreSQL
    C  snowflake-setup  ensure Snowflake database/schema/tables exist (from the SQLAlchemy models)
    B  upload           unsent PostgreSQL rows -> Snowflake
"""

__version__ = "0.1.0"
