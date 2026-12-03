# This LRU cache pairs our own HashMap (engine/hash_map.py) with a doubly linked list.
# The HashMap maps each key to its list node, so a lookup finds the node in average
# O(1). The list keeps entries in recency order: head = most recently used (MRU),
# tail = least recently used (LRU). A hit unlinks the node and moves it to the head;
# a new key is linked at the head; when the cache is over capacity the tail node is
# unlinked and its key removed from the HashMap. All of these are pointer updates plus
# one hash-map operation, so get, put, remove and eviction are average O(1).
# One re-entrant lock guards every public method, so concurrent requests are safe.
# Keys must be int or str (what HashMap supports); bool is rejected because
# True == 1. The cache knows nothing about routes, Ola Maps or ride matching.
import threading

from app.engine.hash_map import HashMap

_MISSING = object()


class _Node:
    def __init__(self, key, value):
        self.key = key
        self.value = value
        self.prev = None
        self.next = None


class DoublyLinkedList:
    """Doubly linked list with head/tail references; O(1) insert and unlink."""

    def __init__(self):
        self.head = None
        self.tail = None
        self._size = 0

    def push_front(self, node):
        node.prev = None
        node.next = self.head
        if self.head is not None:
            self.head.prev = node
        self.head = node
        if self.tail is None:
            self.tail = node
        self._size += 1

    def unlink(self, node):
        if node.prev is not None:
            node.prev.next = node.next
        else:
            self.head = node.next
        if node.next is not None:
            node.next.prev = node.prev
        else:
            self.tail = node.prev
        node.prev = node.next = None
        self._size -= 1

    def move_to_front(self, node):
        if node is self.head:
            return
        self.unlink(node)
        self.push_front(node)

    def pop_back(self):
        """Unlinks and returns the tail node, or None when empty."""
        node = self.tail
        if node is not None:
            self.unlink(node)
        return node

    def clear(self):
        self.head = self.tail = None
        self._size = 0

    def __len__(self):
        return self._size


def _valid_key(key):
    return isinstance(key, (int, str)) and not isinstance(key, bool)


class LRUCache:
    def __init__(self, capacity):
        if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
            raise ValueError(f"capacity must be an integer >= 1, got {capacity!r}")
        self._capacity = capacity
        self._map = HashMap()          # key -> _Node
        self._list = DoublyLinkedList()  # head = MRU, tail = LRU
        self._lock = threading.RLock()

    @property
    def capacity(self):
        return self._capacity

    def get(self, key, default=None):
        """Returns the value and marks the key most recently used; else `default`."""
        if not _valid_key(key):
            return default
        with self._lock:
            node = self._find(key)
            if node is None:
                return default
            self._list.move_to_front(node)
            return node.value

    def put(self, key, value):
        """Inserts or updates a key as most recently used.

        Returns the evicted (key, value) pair if an entry was evicted, else None.
        Raises TypeError for a key that is not an int or str.
        """
        if not _valid_key(key):
            raise TypeError("LRUCache keys must be int or str")
        with self._lock:
            node = self._find(key)
            if node is not None:           # update in place: no duplicate node
                node.value = value
                self._list.move_to_front(node)
                return None
            node = _Node(key, value)
            self._map.put(key, node)
            self._list.push_front(node)
            if len(self._list) > self._capacity:
                lru = self._list.pop_back()
                self._map.remove(lru.key)
                return (lru.key, lru.value)
            return None

    def remove(self, key):
        """Removes a key. Returns True if it was present, False otherwise."""
        if not _valid_key(key):
            return False
        with self._lock:
            node = self._find(key)
            if node is None:
                return False
            self._list.unlink(node)
            self._map.remove(key)
            return True

    def clear(self):
        with self._lock:
            self._map = HashMap()
            self._list.clear()

    def size(self):
        with self._lock:
            return len(self._list)

    def __len__(self):
        return self.size()

    def contains(self, key):
        """True if the key is cached; does not change recency."""
        if not _valid_key(key):
            return False
        with self._lock:
            return self._find(key) is not None

    def keys(self):
        """Keys from most to least recently used (a snapshot)."""
        with self._lock:
            out, node = [], self._list.head
            while node is not None:
                out.append(node.key)
                node = node.next
            return out

    def _find(self, key):
        try:
            return self._map.get(key)
        except KeyError:
            return None
