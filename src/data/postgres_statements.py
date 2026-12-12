from psycopg.pq import TransactionStatus


class PostgresStatements:
    """业务存储的固定 SQL 使用问号占位符，psycopg 使用 %s。"""

    def __init__(self, db):
        self.db = db

    def execute(self, statement, parameters=()):
        return self.db.execute(statement.replace("?", "%s"), parameters)

    @property
    def in_transaction(self):
        return self.db.info.transaction_status != TransactionStatus.IDLE

    def commit(self):
        self.db.commit()

    def rollback(self):
        self.db.rollback()
