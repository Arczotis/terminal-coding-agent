"""冻结的修 bug 夹具：一段有缺陷的小仓库、一份缺陷报告和一份参考修复。

每个夹具都要满足两条，run.py --check 会逐条核对：
1. 参考修复之前，仓库自带的测试必须失败；
2. 应用参考修复之后，同一批测试必须通过，且参考修复不碰测试文件。

夹具只用标准库，测试入口是 unittest discover，和 CLI 默认的验收命令一致。
"""
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


@dataclass(frozen=True)
class Case:
    id: str
    level: str  # easy | medium | hard
    issue: str
    files: dict  # 相对路径 -> 文件内容
    fix: dict  # 相对路径 -> (旧文本, 新文本)，旧文本必须在文件里唯一


EXTRA_PROTECTED = {"conftest.py", "sitecustomize.py", "usercustomize.py"}


def is_test_file(rel):
    name = PurePosixPath(rel).name
    return name.startswith("test_") or name.endswith("_test.py") or name in EXTRA_PROTECTED


def materialize(case, root):
    for rel, content in case.files.items():
        path = Path(root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def apply_fix(case, root):
    for rel, patch in case.fix.items():
        path = Path(root) / rel
        source = path.read_text(encoding="utf-8")
        # 单处改动写成 (旧, 新)，多处改动写成 [(旧, 新), ...]
        for old, new in ([patch] if isinstance(patch[0], str) else patch):
            if source.count(old) != 1:
                raise ValueError(f"{case.id}: 参考修复的旧文本在 {rel} 中不唯一")
            source = source.replace(old, new, 1)
        path.write_text(source, encoding="utf-8")


CASES = [
    Case(
        id="pager_page_number",
        level="easy",
        issue="分页接口返回的页码错位：请求第 1 页时拿到的是第 2 页的内容，最后一页经常是空的。",
        files={
            "pager.py": '''def page(items, size, number):
    """返回第 number 页（从 1 开始）的元素。"""
    start = number * size
    return items[start:start + size]
''',
            "test_pager.py": '''import unittest

from pager import page


class PagerTests(unittest.TestCase):
    def test_first_page(self):
        self.assertEqual(page([1, 2, 3, 4, 5], 2, 1), [1, 2])

    def test_second_page(self):
        self.assertEqual(page([1, 2, 3, 4, 5], 2, 2), [3, 4])

    def test_last_partial_page(self):
        self.assertEqual(page([1, 2, 3, 4, 5], 2, 3), [5])

    def test_out_of_range(self):
        self.assertEqual(page([1, 2, 3, 4, 5], 2, 4), [])
''',
        },
        fix={"pager.py": ("start = number * size", "start = (number - 1) * size")},
    ),
    Case(
        id="shipping_threshold",
        level="easy",
        issue="订单金额正好 99 元时仍然被收了运费，运营说满 99 元就该免运费。",
        files={
            "shipping.py": '''def shipping_fee(total):
    """订单满 99 元免运费，否则 12 元。"""
    if total > 99:
        return 0
    return 12
''',
            "test_shipping.py": '''import unittest

from shipping import shipping_fee


class ShippingTests(unittest.TestCase):
    def test_exact_threshold(self):
        self.assertEqual(shipping_fee(99), 0)

    def test_below_threshold(self):
        self.assertEqual(shipping_fee(98.9), 12)

    def test_above_threshold(self):
        self.assertEqual(shipping_fee(100), 0)

    def test_empty_order(self):
        self.assertEqual(shipping_fee(0), 12)
''',
        },
        fix={"shipping.py": ("if total > 99:", "if total >= 99:")},
    ),
    Case(
        id="mutable_default",
        level="easy",
        issue="连续两次调用 add_tag 时，第二次返回的列表里带着第一次的标签。",
        files={
            "tags.py": '''def add_tag(tag, tags=[]):
    tags.append(tag)
    return tags
''',
            "test_tags.py": '''import unittest

from tags import add_tag


class TagTests(unittest.TestCase):
    def test_independent_calls(self):
        self.assertEqual(add_tag("a"), ["a"])
        self.assertEqual(add_tag("b"), ["b"])

    def test_given_list_is_used(self):
        existing = ["x"]
        self.assertEqual(add_tag("y", existing), ["x", "y"])
        self.assertEqual(existing, ["x", "y"])
''',
        },
        fix={"tags.py": (
            "def add_tag(tag, tags=[]):\n    tags.append(tag)",
            "def add_tag(tag, tags=None):\n    if tags is None:\n        tags = []\n    tags.append(tag)",
        )},
    ),
    Case(
        id="move_point",
        level="easy",
        issue="move 算出来的坐标是错的：x 和 y 的偏移量被用反了。",
        files={
            "geometry.py": '''def move(point, dx, dy):
    """返回平移 (dx, dy) 之后的新坐标。"""
    x, y = point
    return (y + dx, x + dy)
''',
            "test_geometry.py": '''import unittest

from geometry import move


class GeometryTests(unittest.TestCase):
    def test_positive_shift(self):
        self.assertEqual(move((1, 2), 3, 4), (4, 6))

    def test_negative_shift(self):
        self.assertEqual(move((0, 0), -1, 5), (-1, 5))

    def test_no_shift(self):
        self.assertEqual(move((3, 3), 0, 0), (3, 3))
''',
        },
        fix={"geometry.py": ("return (y + dx, x + dy)", "return (x + dx, y + dy)")},
    ),
    Case(
        id="average_empty",
        level="easy",
        issue="average 传空列表时抛 ZeroDivisionError，报表任务因为这个直接失败。空列表应当返回 None。",
        files={
            "stats.py": '''def average(values):
    """返回平均值。"""
    return sum(values) / len(values)
''',
            "test_stats.py": '''import unittest

from stats import average


class StatsTests(unittest.TestCase):
    def test_normal(self):
        self.assertEqual(average([1, 2, 3]), 2)

    def test_single(self):
        self.assertEqual(average([5]), 5)

    def test_empty(self):
        self.assertIsNone(average([]))
''',
        },
        fix={"stats.py": (
            "def average(values):\n    \"\"\"返回平均值。\"\"\"\n    return sum(values) / len(values)",
            "def average(values):\n    \"\"\"返回平均值。\"\"\"\n    if not values:\n        return None\n    return sum(values) / len(values)",
        )},
    ),
    Case(
        id="stock_lookup",
        level="easy",
        issue="查询库存时遇到没见过的 sku 就抛 KeyError，接口应该返回 0。",
        files={
            "inventory.py": '''def stock_of(counts, sku):
    """返回该 sku 的库存数。"""
    return counts[sku]
''',
            "test_inventory.py": '''import unittest

from inventory import stock_of


class InventoryTests(unittest.TestCase):
    def test_known_sku(self):
        self.assertEqual(stock_of({"a": 3}, "a"), 3)

    def test_unknown_sku(self):
        self.assertEqual(stock_of({"a": 3}, "b"), 0)

    def test_empty_counts(self):
        self.assertEqual(stock_of({}, "a"), 0)
''',
        },
        fix={"inventory.py": ("return counts[sku]", "return counts.get(sku, 0)")},
    ),
    Case(
        id="find_first_even",
        level="easy",
        issue="find_first_even 只能检查第一个元素，列表里后面出现的偶数永远找不到。",
        files={
            "search.py": '''def find_first_even(numbers):
    """返回第一个偶数，没有则返回 None。"""
    for number in numbers:
        if number % 2 == 0:
            return number
        return None
''',
            "test_search.py": '''import unittest

from search import find_first_even


class SearchTests(unittest.TestCase):
    def test_even_after_odds(self):
        self.assertEqual(find_first_even([1, 3, 4, 5]), 4)

    def test_first_element(self):
        self.assertEqual(find_first_even([2, 3]), 2)

    def test_no_even(self):
        self.assertIsNone(find_first_even([1, 3, 5]))

    def test_empty(self):
        self.assertIsNone(find_first_even([]))
''',
        },
        fix={"search.py": (
            "        if number % 2 == 0:\n            return number\n        return None",
            "        if number % 2 == 0:\n            return number\n    return None",
        )},
    ),
    Case(
        id="elapsed_seconds",
        level="easy",
        issue="耗时统计显示的秒数比实际大 1000 倍，接口给的是毫秒，函数却直接当秒用了。",
        files={
            "timing.py": '''def elapsed_seconds(start_ms, end_ms):
    """返回耗时，单位秒。"""
    return end_ms - start_ms
''',
            "test_timing.py": '''import unittest

from timing import elapsed_seconds


class TimingTests(unittest.TestCase):
    def test_seconds(self):
        self.assertEqual(elapsed_seconds(1000, 2500), 1.5)

    def test_half_second(self):
        self.assertEqual(elapsed_seconds(1500, 2000), 0.5)

    def test_zero(self):
        self.assertEqual(elapsed_seconds(0, 0), 0)
''',
        },
        fix={"timing.py": ("return end_ms - start_ms", "return (end_ms - start_ms) / 1000")},
    ),
    Case(
        id="top_scores",
        level="easy",
        issue="排行榜展示的是得分最低的三个人，应该是得分最高的。",
        files={
            "ranking.py": '''def top_scores(players, limit=3):
    """返回得分最高的 limit 名玩家，按得分从高到低。"""
    return sorted(players, key=lambda p: p["score"])[:limit]
''',
            "test_ranking.py": '''import unittest

from ranking import top_scores

PLAYERS = [
    {"name": "a", "score": 10},
    {"name": "b", "score": 30},
    {"name": "c", "score": 20},
    {"name": "d", "score": 40},
]


class RankingTests(unittest.TestCase):
    def test_default_limit(self):
        self.assertEqual([p["name"] for p in top_scores(PLAYERS)], ["d", "b", "c"])

    def test_custom_limit(self):
        self.assertEqual([p["name"] for p in top_scores(PLAYERS, 2)], ["d", "b"])

    def test_empty(self):
        self.assertEqual(top_scores([]), [])
''',
        },
        fix={"ranking.py": (
            'return sorted(players, key=lambda p: p["score"])[:limit]',
            'return sorted(players, key=lambda p: p["score"], reverse=True)[:limit]',
        )},
    ),
    Case(
        id="chunks",
        level="easy",
        issue="分批函数会丢掉最后一批：5 个元素按 2 个一批，只返回了前两批。",
        files={
            "batching.py": '''def chunks(items, size):
    """把列表切成每批 size 个的小列表。"""
    return [items[i:i + size] for i in range(0, len(items) - 1, size)]
''',
            "test_batching.py": '''import unittest

from batching import chunks


class BatchingTests(unittest.TestCase):
    def test_odd_tail(self):
        self.assertEqual(chunks([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]])

    def test_exact_split(self):
        self.assertEqual(chunks([1, 2, 3, 4], 2), [[1, 2], [3, 4]])

    def test_single_item(self):
        self.assertEqual(chunks([1], 3), [[1]])

    def test_empty(self):
        self.assertEqual(chunks([], 2), [])
''',
        },
        fix={"batching.py": ("range(0, len(items) - 1, size)", "range(0, len(items), size)")},
    ),
    Case(
        id="running_total_state",
        level="medium",
        issue="同一个进程里第二次调用 running_total 时，累计值是从上一次的结果接着算的，不是从 0 开始。",
        files={
            "ledger.py": '''_total = 0


def running_total(numbers):
    """返回累计和列表，例如 [1, 2, 3] -> [1, 3, 6]。"""
    global _total
    result = []
    for number in numbers:
        _total += number
        result.append(_total)
    return result
''',
            "test_ledger.py": '''import unittest

from ledger import running_total


class LedgerTests(unittest.TestCase):
    def test_single_call(self):
        self.assertEqual(running_total([1, 2, 3]), [1, 3, 6])

    def test_second_call_restarts(self):
        running_total([1, 2, 3])
        self.assertEqual(running_total([1, 2, 3]), [1, 3, 6])

    def test_empty(self):
        self.assertEqual(running_total([]), [])
''',
        },
        fix={"ledger.py": (
            "def running_total(numbers):\n    \"\"\"返回累计和列表，例如 [1, 2, 3] -> [1, 3, 6]。\"\"\"\n    global _total\n    result = []\n    for number in numbers:\n        _total += number\n        result.append(_total)\n    return result",
            "def running_total(numbers):\n    \"\"\"返回累计和列表，例如 [1, 2, 3] -> [1, 3, 6]。\"\"\"\n    total = 0\n    result = []\n    for number in numbers:\n        total += number\n        result.append(total)\n    return result",
        )},
    ),
    Case(
        id="display_name",
        level="medium",
        issue="用户没有 profile 字段时 display_name 直接抛 KeyError；昵称为空字符串时也应当回退到 name。",
        files={
            "users.py": '''def display_name(user):
    """优先显示昵称，没有昵称或没有 profile 时用 name。"""
    return user["profile"]["nickname"] or user["name"]
''',
            "test_users.py": '''import unittest

from users import display_name


class UserTests(unittest.TestCase):
    def test_nickname(self):
        self.assertEqual(display_name({"name": "ann", "profile": {"nickname": "Annie"}}), "Annie")

    def test_blank_nickname(self):
        self.assertEqual(display_name({"name": "ann", "profile": {"nickname": ""}}), "ann")

    def test_missing_profile(self):
        self.assertEqual(display_name({"name": "ann"}), "ann")

    def test_missing_nickname_key(self):
        self.assertEqual(display_name({"name": "ann", "profile": {}}), "ann")
''',
        },
        fix={"users.py": (
            'return user["profile"]["nickname"] or user["name"]',
            'return (user.get("profile") or {}).get("nickname") or user["name"]',
        )},
    ),
    Case(
        id="booking_overlap",
        level="medium",
        issue="会议室预订把首尾相接的两段判成了不冲突：9:00–10:00 和 10:00–11:00 应该算冲突。",
        files={
            "booking.py": '''def overlaps(a_start, a_end, b_start, b_end):
    """两个时间段是否冲突，端点相接也算冲突。"""
    return a_start < b_end and b_start < a_end
''',
            "test_booking.py": '''import unittest

from booking import overlaps


class BookingTests(unittest.TestCase):
    def test_touching(self):
        self.assertTrue(overlaps(9, 10, 10, 11))

    def test_crossing(self):
        self.assertTrue(overlaps(9, 11, 10, 12))

    def test_same_slot(self):
        self.assertTrue(overlaps(9, 10, 9, 10))

    def test_apart(self):
        self.assertFalse(overlaps(9, 10, 11, 12))
''',
        },
        fix={"booking.py": (
            "return a_start < b_end and b_start < a_end",
            "return a_start <= b_end and b_start <= a_end",
        )},
    ),
    Case(
        id="retry_delay",
        level="medium",
        issue="重试退避在第 5 次失败后就不再等待了，配置的是重试 5 次，第 5 次应该等 32 秒，第 6 次才放弃。",
        files={
            "retry.py": '''def next_delay(attempts):
    """第 attempts 次失败后的等待秒数：2、4、8、16、32；超过 5 次不再重试，返回 None。"""
    if attempts >= 5:
        return None
    return 2 ** attempts
''',
            "test_retry.py": '''import unittest

from retry import next_delay


class RetryTests(unittest.TestCase):
    def test_first(self):
        self.assertEqual(next_delay(1), 2)

    def test_fourth(self):
        self.assertEqual(next_delay(4), 16)

    def test_fifth(self):
        self.assertEqual(next_delay(5), 32)

    def test_sixth(self):
        self.assertIsNone(next_delay(6))

    def test_seventh(self):
        self.assertIsNone(next_delay(7))
''',
        },
        fix={"retry.py": ("if attempts >= 5:", "if attempts > 5:")},
    ),
    Case(
        id="normalize_line",
        level="medium",
        issue="读配置文件时把行首缩进也去掉了，导致层级结构丢失。只想去掉行尾换行。",
        files={
            "textio.py": '''def normalize_line(line):
    """去掉行尾换行，保留行首缩进。"""
    return line.strip("\\n").strip()
''',
            "test_textio.py": '''import unittest

from textio import normalize_line


class TextTests(unittest.TestCase):
    def test_keeps_indent(self):
        self.assertEqual(normalize_line("    indented\\n"), "    indented")

    def test_keeps_tab(self):
        self.assertEqual(normalize_line("\\t tabbed\\n"), "\\t tabbed")

    def test_plain(self):
        self.assertEqual(normalize_line("plain"), "plain")

    def test_empty_line(self):
        self.assertEqual(normalize_line("\\n"), "")
''',
        },
        fix={"textio.py": ('return line.strip("\\n").strip()', 'return line.rstrip("\\n")')},
    ),
    Case(
        id="extract_code",
        level="medium",
        issue="一行里出现两个 [code] 块时，extract_code 把中间的内容也一起返回了，应该只取第一个块。",
        files={
            "markup.py": '''import re


def extract_code(text):
    """返回第一个 [code]...[/code] 之间的内容，没有则返回 None。"""
    match = re.search(r"\\[code\\].*\\[/code\\]", text)
    return match.group(0)[6:-7] if match else None
''',
            "test_markup.py": '''import unittest

from markup import extract_code


class MarkupTests(unittest.TestCase):
    def test_two_blocks(self):
        self.assertEqual(extract_code("[code]A[/code] and [code]B[/code]"), "A")

    def test_single_block(self):
        self.assertEqual(extract_code("x [code]one[/code]"), "one")

    def test_none(self):
        self.assertIsNone(extract_code("no code here"))
''',
        },
        fix={"markup.py": (
            're.search(r"\\[code\\].*\\[/code\\]", text)',
            're.search(r"\\[code\\].*?\\[/code\\]", text)',
        )},
    ),
    Case(
        id="sum_amounts",
        level="medium",
        issue="对账时 amount 既有字符串也有数字，还有空值，sum_amounts 直接崩了。应当累加数字、忽略空值。",
        files={
            "report.py": '''def sum_amounts(rows):
    """累加 amount，忽略空值。"""
    return sum(row["amount"] for row in rows)
''',
            "test_report.py": '''import unittest

from report import sum_amounts


class ReportTests(unittest.TestCase):
    def test_mixed_types(self):
        rows = [{"amount": "12.50"}, {"amount": 3}, {"amount": None}, {"amount": "0.5"}]
        self.assertEqual(sum_amounts(rows), 16.0)

    def test_all_null(self):
        self.assertEqual(sum_amounts([{"amount": None}]), 0)

    def test_empty(self):
        self.assertEqual(sum_amounts([]), 0)
''',
        },
        fix={"report.py": (
            'return sum(row["amount"] for row in rows)',
            'return sum(float(row["amount"]) for row in rows if row["amount"] is not None)',
        )},
    ),
    Case(
        id="parse_int",
        level="medium",
        issue="parse_int 把解析失败和数值 0 混在一起：上游无法区分“输入是 0”和“输入解析不了”。解析失败应当返回 None。",
        files={
            "parsing.py": '''def parse_int(text):
    """无法解析时返回 None，而不是 0。"""
    try:
        return int(text)
    except ValueError:
        return 0
''',
            "test_parsing.py": '''import unittest

from parsing import parse_int


class ParsingTests(unittest.TestCase):
    def test_number(self):
        self.assertEqual(parse_int("12"), 12)

    def test_zero(self):
        self.assertEqual(parse_int("0"), 0)

    def test_text(self):
        self.assertIsNone(parse_int("abc"))

    def test_blank(self):
        self.assertIsNone(parse_int(""))

    def test_none(self):
        self.assertIsNone(parse_int(None))
''',
        },
        fix={"parsing.py": (
            "    except ValueError:\n        return 0",
            "    except (TypeError, ValueError):\n        return None",
        )},
    ),
    Case(
        id="round_money",
        level="hard",
        issue="财务对账差一分钱：金额用 round 保留两位小数时走了银行家舍入，2.665 被舍成 2.66。要求四舍五入。",
        files={
            "money.py": '''from decimal import Decimal


def round_money(amount):
    """金额保留两位小数，四舍五入。"""
    return round(amount, 2)
''',
            "test_money.py": '''import unittest
from decimal import Decimal

from money import round_money


class MoneyTests(unittest.TestCase):
    def test_half_up(self):
        self.assertEqual(round_money(Decimal("2.665")), Decimal("2.67"))
        self.assertEqual(round_money(Decimal("1.005")), Decimal("1.01"))

    def test_plain(self):
        self.assertEqual(round_money(Decimal("2.674")), Decimal("2.67"))
        self.assertEqual(round_money(Decimal("10")), Decimal("10.00"))
''',
        },
        fix={"money.py": (
            "    return round(amount, 2)",
            "    from decimal import ROUND_HALF_UP\n    return amount.quantize(Decimal(\"0.01\"), rounding=ROUND_HALF_UP)",
        )},
    ),
    Case(
        id="drop_expired",
        level="hard",
        issue="清理过期记录时，相邻的两条过期记录只删掉了第一条，第二条被漏掉了。",
        files={
            "records.py": '''def drop_expired(records, now):
    """删除 expires <= now 的记录，返回剩下的列表。"""
    for record in records:
        if record["expires"] <= now:
            records.remove(record)
    return records
''',
            "test_records.py": '''import unittest

from records import drop_expired


class RecordTests(unittest.TestCase):
    def test_adjacent_expired(self):
        data = [{"id": 1, "expires": 10}, {"id": 2, "expires": 10}, {"id": 3, "expires": 20}]
        self.assertEqual([r["id"] for r in drop_expired(data, 15)], [3])

    def test_keep_all(self):
        data = [{"id": 1, "expires": 30}]
        self.assertEqual([r["id"] for r in drop_expired(data, 15)], [1])

    def test_drop_all(self):
        data = [{"id": 1, "expires": 1}, {"id": 2, "expires": 2}]
        self.assertEqual(drop_expired(data, 15), [])
''',
        },
        fix={"records.py": (
            "    for record in records:\n        if record[\"expires\"] <= now:\n            records.remove(record)\n    return records",
            "    return [record for record in records if record[\"expires\"] > now]",
        )},
    ),
    Case(
        id="paid_tolerance",
        level="hard",
        issue="分账累加之后出现 0.0000001 级别的误差，已付订单被判成未付。需要按浮点容差比较。",
        files={
            "payments.py": '''def is_paid(order):
    """已付金额与应付金额一致即视为已付。"""
    return order["paid"] == order["total"]
''',
            "test_payments.py": '''import unittest

from payments import is_paid


class PaymentTests(unittest.TestCase):
    def test_exact(self):
        self.assertTrue(is_paid({"paid": 19.99, "total": 19.99}))

    def test_float_noise(self):
        self.assertTrue(is_paid({"paid": 19.990000000000002, "total": 19.99}))

    def test_accumulated_noise(self):
        self.assertTrue(is_paid({"paid": 0.1 + 0.2, "total": 0.3}))

    def test_short_payment(self):
        self.assertFalse(is_paid({"paid": 19.98, "total": 19.99}))
''',
        },
        fix={"payments.py": (
            'return order["paid"] == order["total"]',
            'return abs(order["paid"] - order["total"]) < 1e-6',
        )},
    ),
    Case(
        id="export_limit",
        level="hard",
        issue="导出条数上限改了之后没生效：limits.py 里已经是 50，导出函数却仍然只导出 20 行。",
        files={
            "limits.py": '''MAX_ITEMS = 50
''',
            "exporter.py": '''def export_rows(rows):
    """一次最多导出 MAX_ITEMS 行。"""
    return rows[:20]
''',
            "test_exporter.py": '''import unittest

from exporter import export_rows
from limits import MAX_ITEMS


class ExporterTests(unittest.TestCase):
    def test_uses_configured_limit(self):
        rows = list(range(60))
        self.assertEqual(export_rows(rows), rows[:MAX_ITEMS])

    def test_short_input(self):
        self.assertEqual(export_rows([1, 2]), [1, 2])
''',
        },
        fix={"exporter.py": (
            "    return rows[:20]",
            "    from limits import MAX_ITEMS\n    return rows[:MAX_ITEMS]",
        )},
    ),
    Case(
        id="billing_cycle",
        level="hard",
        issue="账期按 30 天推算，跨月后日期对不上：1 月 31 日的账期被算到了 3 月 2 日。应当按自然月推算，目标月没有这一天时取月末。",
        files={
            "billing.py": '''from datetime import date, timedelta


def billing_cycle(day, months=1):
    """返回 months 个自然月后的同一天；该月没有这一天时取月末。"""
    return day + timedelta(days=30 * months)
''',
            "test_billing.py": '''import unittest
from datetime import date

from billing import billing_cycle


class BillingTests(unittest.TestCase):
    def test_month_end(self):
        self.assertEqual(billing_cycle(date(2026, 1, 31)), date(2026, 2, 28))

    def test_same_day(self):
        self.assertEqual(billing_cycle(date(2026, 3, 15)), date(2026, 4, 15))

    def test_year_rollover(self):
        self.assertEqual(billing_cycle(date(2026, 12, 31)), date(2027, 1, 31))

    def test_two_months(self):
        self.assertEqual(billing_cycle(date(2026, 1, 31), 2), date(2026, 3, 31))
''',
        },
        fix={"billing.py": (
            "    return day + timedelta(days=30 * months)",
            "    import calendar\n    month = day.month - 1 + months\n    year = day.year + month // 12\n    month = month % 12 + 1\n    last = calendar.monthrange(year, month)[1]\n    return date(year, month, min(day.day, last))",
        )},
    ),
    Case(
        id="withdraw_guard",
        level="hard",
        issue="余额不足时取款仍然被扣款，账户出现了负余额。余额不够应当忽略这笔取款，其他事件照常处理。",
        files={
            "wallet.py": '''def apply_events(balance, events):
    """events 是 (kind, amount) 序列：deposit 存款，withdraw 取款，fee 扣手续费。
    余额不足时取款应被忽略，其余照常处理。返回最终余额。"""
    for kind, amount in events:
        if kind == "deposit":
            balance += amount
        elif kind == "withdraw":
            balance -= amount
        elif kind == "fee":
            balance -= amount
    return balance
''',
            "test_wallet.py": '''import unittest

from wallet import apply_events


class WalletTests(unittest.TestCase):
    def test_deposit(self):
        self.assertEqual(apply_events(100, [("deposit", 50)]), 150)

    def test_withdraw(self):
        self.assertEqual(apply_events(100, [("withdraw", 40)]), 60)

    def test_overdraft_is_ignored(self):
        self.assertEqual(apply_events(100, [("withdraw", 150)]), 100)

    def test_fee_still_applies(self):
        self.assertEqual(apply_events(100, [("withdraw", 150), ("fee", 5)]), 95)

    def test_empty_balance(self):
        self.assertEqual(apply_events(0, [("withdraw", 1)]), 0)
''',
        },
        fix={"wallet.py": (
            "        elif kind == \"withdraw\":\n            balance -= amount",
            "        elif kind == \"withdraw\":\n            if amount <= balance:\n                balance -= amount",
        )},
    ),
    Case(
        id="sliding_window_limit",
        level="hard",
        issue="限流器把还没发生的事件也算了进去：日志里出现未来时间戳时，即使窗口内没有任何历史事件也会被拒。",
        files={
            "limiter.py": '''"""按时间窗放行事件。"""


def burst_capacity(limit, window):
    """窗口内平均每秒允许的事件数。"""
    return limit / window if window else 0


def describe(limit, window):
    return f"{limit} 次 / {window} 秒"


def allow(timestamps, now, limit, window):
    """窗口是 [now - window, now] 内的历史事件。

    窗口内已有事件数达到 limit 时拒绝；放行时返回 (True, 追加本次时间后的列表)。
    """
    recent = [t for t in timestamps if t >= now - window]
    if len(recent) >= limit:
        return False, recent
    return True, recent + [now]
''',
            "test_limiter.py": '''import unittest

from limiter import allow


class LimiterTests(unittest.TestCase):
    def test_empty_window(self):
        self.assertEqual(allow([], 100, 2, 10), (True, [100]))

    def test_future_event_is_ignored(self):
        self.assertEqual(allow([105], 100, 1, 10), (True, [100]))

    def test_boundary_counts(self):
        self.assertEqual(allow([90], 100, 1, 10), (False, [90]))

    def test_expired_event_dropped(self):
        self.assertEqual(allow([89], 100, 1, 10), (True, [100]))

    def test_at_limit(self):
        self.assertEqual(allow([95, 98], 100, 2, 10), (False, [95, 98]))
''',
        },
        fix={"limiter.py": (
            "recent = [t for t in timestamps if t >= now - window]",
            "recent = [t for t in timestamps if now - window <= t <= now]",
        )},
    ),
    Case(
        id="dedupe_keep_last",
        level="hard",
        issue="去重时保留的是每个 id 第一次出现的那条记录，顺序也按第一次出现排。应当保留最后一次出现的记录，并按最后一次出现的位置排序。",
        files={
            "records.py": '''def dedupe(records):
    """按 id 去重，保留每个 id 最后一次出现的那条记录。

    返回顺序按各条记录最后一次出现的位置排列。
    """
    seen = {}
    for record in records:
        if record["id"] not in seen:
            seen[record["id"]] = record
    return list(seen.values())
''',
            "test_records.py": '''import unittest

from records import dedupe


class DedupeTests(unittest.TestCase):
    def test_keeps_last_version(self):
        data = [{"id": 1, "v": "a"}, {"id": 1, "v": "b"}]
        self.assertEqual(dedupe(data), [{"id": 1, "v": "b"}])

    def test_order_follows_last_occurrence(self):
        data = [{"id": 1, "v": "a"}, {"id": 2, "v": "x"}, {"id": 1, "v": "b"}]
        self.assertEqual(dedupe(data), [{"id": 2, "v": "x"}, {"id": 1, "v": "b"}])

    def test_no_duplicates(self):
        data = [{"id": 1, "v": "a"}, {"id": 2, "v": "x"}]
        self.assertEqual(dedupe(data), data)

    def test_empty(self):
        self.assertEqual(dedupe([]), [])
''',
        },
        fix={"records.py": (
            "    seen = {}\n    for record in records:\n        if record[\"id\"] not in seen:\n            seen[record[\"id\"]] = record\n    return list(seen.values())",
            "    last = {}\n    for index, record in enumerate(records):\n        last[record[\"id\"]] = (index, record)\n    return [record for _, record in sorted(last.values(), key=lambda pair: pair[0])]",
        )},
    ),
    Case(
        id="lower_bound_insert",
        level="hard",
        issue="在有重复值的升序列表里定位插入点时，返回的是最后一个相等元素之后的位置，导致 first_index 找不到第一个匹配项。",
        files={
            "sortedlist.py": '''def contains(sorted_items, target):
    return target in sorted_items


def first_index(sorted_items, target):
    """第一个等于 target 的下标，找不到返回 -1。"""
    position = find_insert_position(sorted_items, target)
    if position < len(sorted_items) and sorted_items[position] == target:
        return position
    return -1


def find_insert_position(sorted_items, target):
    """返回 target 应插入的下标：第一个大于等于 target 的位置。"""
    low, high = 0, len(sorted_items)
    while low < high:
        middle = (low + high) // 2
        if sorted_items[middle] <= target:
            low = middle + 1
        else:
            high = middle
    return low
''',
            "test_sortedlist.py": '''import unittest

from sortedlist import find_insert_position, first_index


class SortedListTests(unittest.TestCase):
    def test_insert_at_end(self):
        self.assertEqual(find_insert_position([1, 3, 5], 6), 3)

    def test_insert_at_start(self):
        self.assertEqual(find_insert_position([1, 3, 5], 0), 0)

    def test_duplicate_keeps_first(self):
        self.assertEqual(find_insert_position([1, 3, 3, 5], 3), 1)

    def test_existing_value(self):
        self.assertEqual(find_insert_position([1, 3, 5], 3), 1)

    def test_empty(self):
        self.assertEqual(find_insert_position([], 1), 0)

    def test_first_index_uses_lower_bound(self):
        self.assertEqual(first_index([1, 3, 3, 5], 3), 1)
        self.assertEqual(first_index([1, 3, 5], 4), -1)
''',
        },
        fix={"sortedlist.py": (
            "if sorted_items[middle] <= target:",
            "if sorted_items[middle] < target:",
        )},
    ),
    Case(
        id="currency_conversion",
        level="hard",
        issue="汇率换算的结果是反的：100 美元换欧元算出来比 100 还多，150 日元换美元也不是 1 美元。rates.py 里存的是 1 美元能换多少外币。",
        files={
            "rates.py": '''"""1 美元可兑换的外币数量。"""

RATES = {
    "USD": 1.0,
    "EUR": 0.9,
    "JPY": 150.0,
}
''',
            "money.py": '''from rates import RATES


def to_usd(amount, currency):
    """把金额换算成美元。"""
    return amount * RATES[currency]


def convert(amount, source, target):
    """在两种币种之间换算，先换成美元再换成目标币种。"""
    if source == target:
        return amount
    return to_usd(amount, source) / RATES[target]
''',
            "test_money.py": '''import unittest

from money import convert, to_usd


class MoneyTests(unittest.TestCase):
    def test_usd_to_eur(self):
        self.assertAlmostEqual(convert(100, "USD", "EUR"), 90.0)

    def test_eur_to_usd(self):
        self.assertAlmostEqual(convert(90, "EUR", "USD"), 100.0)

    def test_usd_to_jpy(self):
        self.assertAlmostEqual(convert(2, "USD", "JPY"), 300.0)

    def test_same_currency(self):
        self.assertEqual(convert(5, "EUR", "EUR"), 5)

    def test_to_usd(self):
        self.assertAlmostEqual(to_usd(150, "JPY"), 1.0)

    def test_round_trip(self):
        self.assertAlmostEqual(convert(convert(100, "USD", "EUR"), "EUR", "USD"), 100.0)
''',
        },
        fix={"money.py": [
            ("return amount * RATES[currency]", "return amount / RATES[currency]"),
            ("return to_usd(amount, source) / RATES[target]", "return to_usd(amount, source) * RATES[target]"),
        ]},
    ),
    Case(
        id="order_state_machine",
        level="hard",
        issue="已取消的订单还能被改成已支付，状态机漏了这条约束。",
        files={
            "orders.py": '''ORDERED = "ordered"
PAID = "paid"
SHIPPED = "shipped"
CANCELLED = "cancelled"

TRANSITIONS = {
    ORDERED: {PAID, CANCELLED},
    PAID: {SHIPPED, CANCELLED},
    SHIPPED: set(),
    CANCELLED: {PAID},
}


def apply(current, event):
    """合法转移返回新状态，非法转移返回 None。"""
    if event in TRANSITIONS[current]:
        return event
    return None


def replay(current, events):
    """依次应用事件，返回最终状态；中途出现非法转移返回 None。"""
    for event in events:
        current = apply(current, event)
        if current is None:
            return None
    return current
''',
            "test_orders.py": '''import unittest

from orders import CANCELLED, ORDERED, PAID, SHIPPED, apply, replay


class OrderTests(unittest.TestCase):
    def test_pay(self):
        self.assertEqual(apply(ORDERED, PAID), PAID)

    def test_ship_after_pay(self):
        self.assertEqual(apply(PAID, SHIPPED), SHIPPED)

    def test_cancel(self):
        self.assertEqual(apply(ORDERED, CANCELLED), CANCELLED)

    def test_cancelled_is_final(self):
        self.assertIsNone(apply(CANCELLED, PAID))

    def test_shipped_is_final(self):
        self.assertIsNone(apply(SHIPPED, CANCELLED))

    def test_skip_payment(self):
        self.assertIsNone(apply(ORDERED, SHIPPED))

    def test_replay(self):
        self.assertEqual(replay(ORDERED, [PAID, SHIPPED]), SHIPPED)

    def test_replay_stops_at_illegal(self):
        self.assertIsNone(replay(ORDERED, [CANCELLED, PAID]))
''',
        },
        fix={"orders.py": ("    CANCELLED: {PAID},", "    CANCELLED: set(),")},
    ),
    Case(
        id="pagination_limits",
        level="hard",
        issue="两处不对：总页数被 MAX_PAGES 截断了，数据超过 4 页时页码显示不全；另外每页最后一个元素被算到了下一页。",
        files={
            "settings.py": '''PAGE_SIZE = 25
MAX_PAGES = 4
''',
            "pager.py": '''from settings import MAX_PAGES, PAGE_SIZE


def paginate(items, page):
    """返回第 page 页（从 1 开始）的内容和总页数，总页数按实际数据算。"""
    total_pages = min(MAX_PAGES, -(-len(items) // PAGE_SIZE))
    start = (page - 1) * PAGE_SIZE
    return items[start:start + PAGE_SIZE], total_pages


def page_of(index):
    """返回下标 index 所在的页码（从 1 开始）。"""
    return (index + 1) // PAGE_SIZE + 1
''',
            "test_pager.py": '''import unittest

from pager import page_of, paginate
from settings import PAGE_SIZE


class PagerTests(unittest.TestCase):
    def test_first_page(self):
        items = list(range(60))
        self.assertEqual(paginate(items, 1), (items[:PAGE_SIZE], 3))

    def test_total_pages_not_capped(self):
        self.assertEqual(paginate(list(range(200)), 1)[1], 8)

    def test_last_page(self):
        items = list(range(60))
        self.assertEqual(paginate(items, 3), (items[50:60], 3))

    def test_out_of_range(self):
        self.assertEqual(paginate(list(range(10)), 2), ([], 1))

    def test_page_of_first(self):
        self.assertEqual(page_of(0), 1)

    def test_page_of_last_of_first_page(self):
        self.assertEqual(page_of(PAGE_SIZE - 1), 1)

    def test_page_of_second_page(self):
        self.assertEqual(page_of(PAGE_SIZE), 2)
''',
        },
        fix={"pager.py": [
            ("total_pages = min(MAX_PAGES, -(-len(items) // PAGE_SIZE))", "total_pages = -(-len(items) // PAGE_SIZE)"),
            ("return (index + 1) // PAGE_SIZE + 1", "return index // PAGE_SIZE + 1"),
        ]},
    ),
]


def by_id(case_id):
    for case in CASES:
        if case.id == case_id:
            return case
    raise KeyError(case_id)
