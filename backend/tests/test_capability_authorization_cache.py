from sqlalchemy import event


def test_同一会话写权限授权只查一次(db, book, admin_user):
    from app.accounting import capabilities as caps

    caps.book_read(db, admin_user, book.id)
    statements: list[str] = []
    bind = db.get_bind()

    @event.listens_for(bind, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, executemany):  # noqa: ANN001
        statements.append(statement)

    try:
        caps.book_write(db, admin_user, book.id)
        caps.book_write(db, admin_user, book.id)
    finally:
        event.remove(bind, "before_cursor_execute", capture)

    reads = [
        statement for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and "FROM sys_user_book" in statement
    ]
    assert len(reads) == 1, reads
