# SPDX-License-Identifier: GPL-3.0-only
from mitcad_axis_bridge.discovery import Instance, choose_instance

A, B = Instance("a", 100), Instance("b", 200)


def test_one_instance_is_chosen():
    assert choose_instance([A]) == A


def test_the_foreground_instance_wins():
    assert choose_instance([A, B], foreground=200) == B


def test_an_explicit_instance_or_nothing():
    assert choose_instance([A, B], requested="b") == B
    assert choose_instance([A, B], requested="c") is None


def test_no_instance():
    assert choose_instance([]) is None


def test_several_without_foreground_take_the_first():
    assert choose_instance([A, B], foreground=999) == A
