from sqlalchemy import text


def test_删除科目所查的引用表都有科目索引(db):
    expected = {
        ("period_opening", "ix_period_opening_subject"),
        ("bank_statement", "ix_bank_statement_account_subject"),
        ("bank_statement_row_subject", "ix_bank_statement_row_subject_subject"),
        ("bank_statement_rule", "ix_bank_statement_rule_subject"),
        ("invoice_rule", "ix_invoice_rule_subject"),
        ("report_result", "ix_report_result_book"),
        ("sharedcard_recon", "ix_sharedcard_recon_book"),
        ("sharedcard_recon", "ix_sharedcard_recon_root"),
        ("sharedcard_alloc", "ix_sharedcard_alloc_row_stmt"),
        ("sys_user_book", "ix_sys_user_book_book"),
    }
    actual = {
        (table, index)
        for table, index in db.execute(text(
            "SELECT tablename, indexname FROM pg_indexes "
            "WHERE schemaname = current_schema()"
        )).all()
    }

    assert expected <= actual
