# SPDX-License-Identifier: GPL-3.0-only
from printframe.app import parse_ranges


def test_page_ranges():
    assert parse_ranges("1-3, 5", 10) == [0, 1, 2, 4]
    assert parse_ranges("8-", 10) == [7, 8, 9]
    assert parse_ranges("2, 2, 99", 10) == [1]
