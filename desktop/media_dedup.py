"""Exact Hamming radius-three lookup using four 16-bit blocks (no approximate pruning)."""
from collections import defaultdict


class FingerprintIndex:
    def __init__(self, rows=()):
        self.rows = {}
        self.buckets = defaultdict(set)
        for row in rows:
            self.add(row['id'], row['fingerprint'], row['content_length'])

    @staticmethod
    def keys(value):
        return [(offset, (value >> (offset*16)) & 65535) for offset in range(4)]

    def remove(self, post_id):
        prior = self.rows.pop(post_id, None)
        if prior is not None:
            for key in self.keys(prior[0]):
                bucket = self.buckets[key]
                bucket.discard(post_id)
                if not bucket: del self.buckets[key]

    def add(self, post_id, fingerprint, length):
        self.remove(post_id)
        value = int(fingerprint, 16)
        self.rows[post_id] = value, length
        if length >= 30:
            for key in self.keys(value): self.buckets[key].add(post_id)

    def match(self, fingerprint, length, exclude=None):
        if length < 30: return None
        value = int(fingerprint, 16)
        candidates = set()
        for key in self.keys(value): candidates.update(self.buckets.get(key, ()))
        return next((post_id for post_id in sorted(candidates)
                     if post_id != exclude and (value ^ self.rows[post_id][0]).bit_count() <= 3), None)
