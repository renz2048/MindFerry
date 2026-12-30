"""Tests for the durable multi-agent event and extension planning engine."""
import unittest
from mindferry.sync_engine import Event, merge_events, project_events, extension_diff

class SyncEngineTests(unittest.TestCase):
    def event(self, eid, source, parents=(), text='x', object_id=None):
        return Event(id=eid, object_id=object_id or eid, source=source, parents=tuple(parents),
                     revision=eid + '-rev', title=eid, body=text, recipients=('all',))

    def test_parallel_branches_are_retained_and_topologically_sorted(self):
        base = self.event('A','codex',text='base')
        left = self.event('C1','codex',('A',),text='left')
        right = self.event('Z1','zcode',('A',),text='right')
        merged = merge_events([base, right, left])
        self.assertEqual([e.id for e in merged.events], ['A','C1','Z1'])
        self.assertEqual(merged.branches, (('C1',),('Z1',)))
        self.assertFalse(merged.conflicts)

    def test_same_object_changed_revision_is_conflict(self):
        old = self.event('A','codex',text='old',object_id='fact')
        new = self.event('B','zcode',('A',),text='new',object_id='fact')
        result = merge_events([old,new])
        self.assertEqual(len(result.conflicts), 1)
        self.assertEqual(result.conflicts[0]['object_id'], 'fact')
        self.assertEqual([e.id for e in result.events], ['A','B'])

    def test_incremental_projection_excludes_known_ids_and_rejects_missing_parent(self):
        known = [self.event('A','codex')]
        fresh = [self.event('A','codex'), self.event('B','zcode',('A',)), self.event('C','dsh',('M',))]
        result = merge_events(known + fresh, known_ids=('A',))
        self.assertEqual([e.id for e in result.new], ['B'])
        self.assertEqual(result.unresolved, ('C',))
        projected = project_events(result.events, target='zcode', allowed_sources={'codex','zcode'})
        self.assertEqual([e.id for e in projected], ['A','B'])

    def test_extension_diff_is_versioned_and_never_treats_same_name_as_same(self):
        old = [{'id':'obsidian:setup','name':'setup','package':'obsidian','version':'1'}]
        new = old + [{'id':'github:setup','name':'setup','package':'github','version':'2'}]
        diff = extension_diff(old,new)
        self.assertEqual([x['id'] for x in diff['added']], ['github:setup'])
        self.assertEqual(diff['removed'], [])

if __name__ == '__main__': unittest.main()
