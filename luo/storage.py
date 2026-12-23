"""Every database is opened here."""
import sqlite3


def connect(*args, **options):
    """sqlite3.connect whose larger statements work inside the fence.

    SQLite wants a temporary file for them and first asks whether a folder may be entered and
    written. The fence answers no for every folder, also the ones it allows, and the statement
    fails with SQLITE_IOERR_GETTEMPPATH. Memory needs no folder."""
    db = sqlite3.connect(*args, **options)
    try:
        db.execute('PRAGMA temp_store=MEMORY')
    except BaseException:
        db.close()
        raise
    return db
