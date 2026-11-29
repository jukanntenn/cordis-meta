"""Port of ``packages/core/tests/utils.spec.ts``."""

from cordis import DisposableList

a = {"name": "a"}
b = {"name": "b"}
c = {"name": "c"}
d = {"name": "d"}


class TestDisposableList:
    def test_iterates_unshifted_entries_before_pushed_ones(self):
        list_ = DisposableList()
        list_.push(a)
        list_.unshift(b)
        list_.push(c)
        list_.unshift(d)
        assert list(list_) == [d, b, a, c]
        assert list_.length == 4

    def test_disposer_removes_its_own_entry_after_a_later_push(self):
        list_ = DisposableList()
        dispose_a = list_.push(a)
        dispose_b = list_.push(b)

        dispose_a()
        assert list(list_) == [b]

        dispose_b()
        assert list(list_) == []

    def test_disposer_removes_its_own_entry_after_a_later_unshift(self):
        list_ = DisposableList()
        dispose_a = list_.unshift(a)
        dispose_b = list_.unshift(b)

        dispose_a()
        assert list(list_) == [b]

        dispose_b()
        assert list(list_) == []

    def test_delete_removes_the_entry_it_was_given(self):
        list_ = DisposableList()
        list_.push(a)
        list_.push(b)

        assert list_.delete(a) is True
        assert list(list_) == [b]
        assert list_.delete(a) is False

    def test_delete_removes_an_unshifted_entry(self):
        list_ = DisposableList()
        list_.push(a)
        list_.unshift(b)

        assert list_.delete(b) is True
        assert list(list_) == [a]
        assert list_.delete(b) is False

    def test_clear_removes_every_entry_and_returns_them_in_order(self):
        list_ = DisposableList()
        list_.push(a)
        list_.unshift(b)

        assert list_.clear() == [b, a]
        assert list(list_) == []
        assert list_.length == 0
