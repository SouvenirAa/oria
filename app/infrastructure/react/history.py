"""A compacted projection of a verified prefix of the durable conversation."""

from uuid import UUID

from app.infrastructure.react.context import SUMMARY_FIELDS, digest, encoded


CHECKPOINT_KEY = 'conversation_summary_checkpoint'
SCHEMA_VERSION = 1


class ConversationHistory:
    def __init__(self, messages, source_message_id, saved=None):
        self.rows = [row for row in messages if row['role'] in ('user', 'assistant') and row.get('redacted_at') is None]
        self.source_index = next((index for index, row in enumerate(self.rows)
                                  if row['id'] == source_message_id and row['role'] == 'user'), 0)
        self.saved = None
        self.covered = 0
        if isinstance(saved, dict) and type(saved.get('version')) is int and saved['version'] == SCHEMA_VERSION:
            covered = next((index + 1 for index, row in enumerate(self.rows[:self.source_index])
                            if str(row['id']) == saved.get('through_message_id') and row['role'] == 'assistant'), 0)
            fields = saved.get('summary')
            refs = saved.get('evidence_refs')
            if (covered and saved.get('through_sequence') == self.rows[covered - 1].get('sequence')
                    and saved.get('prefix_sha256') == self._fingerprint(covered)
                    and isinstance(saved.get('summary_id'), str) and saved['summary_id']
                    and isinstance(fields, dict) and set(fields) == set(SUMMARY_FIELDS)
                    and all(isinstance(text, str) and 0 < len(text) <= 4096 for text in fields.values())
                    and isinstance(refs, list) and len(refs) <= 64 and all(isinstance(ref, str) for ref in refs)):
                self.set_checkpoint(saved, covered)

    def _fingerprint(self, covered):
        return digest([[str(row['id']), row.get('sequence'), row['role'], row['body']]
                       for row in self.rows[:covered]])

    @property
    def marker(self):
        if self.saved is None:
            return None
        return self.render_checkpoint(self.saved)

    @staticmethod
    def render_checkpoint(saved):
        return encoded({'historical_summary': saved['summary'],
                        'historical_evidence_refs': saved['evidence_refs']}).decode()

    @staticmethod
    def _body(row):
        return row['body'].get('text', '')

    def messages(self):
        prefix = [{'role': 'user', 'content': self.marker}] if self.saved else []
        return prefix + [{'role': row['role'], 'content': self._body(row), '_id': str(row['id']),
                          'consumed': index != self.source_index}
                         for index, row in enumerate(self.rows)
                         if index >= self.covered]

    def covered_prefix(self, groups, eligible):
        """Match original rows in order before trusting any SDK-normalized text."""
        offset = int(self.saved is not None)
        if not self.rows or type(self.rows[self.source_index].get('sequence')) is not int:
            return 0, 0
        if offset and (not groups or not self.contains_marker(groups[0])):
            return 0, 0
        through, matched = self.covered, offset
        for index in range(self.covered, self.source_index):
            position = offset + index - self.covered
            if position not in eligible:
                break
            group, row = groups[position], self.rows[index]
            if (len(group) != 1 or group[0]['role'] != row['role'] or group[0]['content'] != self._body(row)):
                break
            if row['role'] == 'assistant' and type(row.get('sequence')) is int:
                through, matched = index + 1, position + 1
        return (through, matched) if through > self.covered else (0, 0)

    def contains_marker(self, group):
        return (self.saved is not None and len(group) == 1 and group[0]['role'] == 'user'
                and group[0]['content'] == self.marker)

    def covered_ids(self, through):
        return [str(row['id']) for row in self.rows[self.covered:through]]

    def evidence_refs(self, through):
        refs = list(self.saved['evidence_refs']) if self.saved else []
        for row in self.rows[self.covered:through]:
            for citation in (row['body'].get('result') or {}).get('citations') or ():
                try:
                    ref = str(UUID(citation['evidence_id']))
                except (KeyError, ValueError, TypeError, AttributeError):
                    continue
                refs.append(ref)
        return list(dict.fromkeys(refs))[:64]

    def new_checkpoint(self, through, summary):
        return {'version': SCHEMA_VERSION, 'summary_id': summary['summary_id'],
                'through_message_id': str(self.rows[through - 1]['id']),
                'through_sequence': self.rows[through - 1]['sequence'],
                'source_sequence': self.rows[self.source_index]['sequence'],
                'prefix_sha256': self._fingerprint(through),
                'summary': {key: summary[key] for key in SUMMARY_FIELDS}, 'evidence_refs': summary['evidence_refs']}

    def set_checkpoint(self, saved, covered):
        self.saved, self.covered = saved, covered
