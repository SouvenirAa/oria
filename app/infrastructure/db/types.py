import sqlalchemy as sa


class MinorUnits(sa.TypeDecorator):
    """数据库仍为 BIGINT；规范写入入口拒绝小数、字符串和 bool。"""

    impl = sa.BigInteger
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is not None and type(value) is not int:
            raise TypeError("Money in minor units must be an integer or None")
        return value
