"""Publication changes over fictional Raw; no project data access."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import UUID
import json
import unittest

import publication as pub
from test_raw_admission import inputs, review_for


class PublicationChangesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)/'data'; self.path = self.root/'EXAMPLE'/'raw.json'
        self.path.parent.mkdir(parents=True)
        self.packet, _ = inputs(); self.write()
        self.checks = {k: 'fictional assertion' for k in ('forward','reverse','data_only')}
        self.first = self.publish(self.begin(True))

    def write(self):
        self.path.write_text(json.dumps(self.packet))

    def begin(self, initialize=False):
        return pub.begin(self.root, 'EXAMPLE', pub.snapshot(self.root,'EXAMPLE'), 'fictional authorization', initialize)

    def publish(self, tx):
        return pub.publish(self.root,'EXAMPLE',tx['transaction_id'],pub.snapshot(self.root,'EXAMPLE'),
                           self.checks,raw_review=review_for([self.packet]))

    def add(self, n):
        row = deepcopy(self.packet['records'][0]); row['id'] = 'data_' + str(UUID(int=n,version=4))
        self.packet['records'].append(row); self.write(); return row['id']

    def test_record_changes_chain_keeps_intermediate_edits(self):
        tx=self.begin(); rid=self.add(5678); second=self.publish(tx)
        tx=self.begin(); self.packet['records'][-1]['value'].update(raw='9',decimal='9');self.write();self.publish(tx)
        tx=self.begin(); self.packet['records'].pop();self.write();last=self.publish(tx)
        batches=pub.changes_since(self.root,'EXAMPLE',self.first,last)
        self.assertEqual(len(batches),3)
        deltas=[b['changes']['EXAMPLE/raw.json']['collections']['records'] for b in batches]
        self.assertEqual(deltas[0]['added'],[rid]);self.assertEqual(deltas[1]['modified'],[rid])
        self.assertEqual(deltas[2]['removed'],[rid])
        self.assertEqual(pub.changes_since(self.root,'EXAMPLE',second,last),batches[1:])

    def test_pending_orphan_can_be_rebuilt_after_correction_then_is_immutable(self):
        tx=self.begin();self.add(5678)
        original=pub.write_json
        def fail_current(path,value):
            if value.get('status')=='published':raise OSError('simulated current record write failure')
            return original(path,value)
        with patch.object(pub,'write_json',fail_current):
            with self.assertRaises(OSError):self.publish(tx)
        journal=self.root/'publications'/'EXAMPLE'/(tx['transaction_id']+'.json')
        before=journal.read_bytes()
        self.assertEqual(pub.load_record(pub.publication_path(self.root,'EXAMPLE'),'EXAMPLE')['status'],'pending')
        self.packet['records'][-1]['value'].update(raw='11',decimal='11');self.write()
        current=self.publish(tx)
        self.assertNotEqual(before,journal.read_bytes())
        saved=journal.read_bytes();self.assertEqual(self.publish(tx),current)
        self.assertEqual(saved,journal.read_bytes());self.assertEqual(pub.verify(self.root,'EXAMPLE'),current)

    def test_legacy_baseline_supported_declared_damage_rejected(self):
        legacy=deepcopy(self.first);legacy.pop('change_log')
        pub.publication_path(self.root,'EXAMPLE').write_text(json.dumps(legacy))
        tx=self.begin();self.add(5678);current=self.publish(tx)
        batches=pub.changes_since(self.root,'EXAMPLE',legacy,current)
        self.assertEqual(len(batches),1);self.assertIsNone(batches[0]['previous'])
        unknown={**legacy,'transaction_id':'unknown'}
        self.assertIsNone(pub.changes_since(self.root,'EXAMPLE',unknown,current))
        journal=self.root/current['change_log']['path'];journal.write_bytes(journal.read_bytes()+b' ')
        with self.assertRaisesRegex(ValueError,'字节与绑定不符'):pub.verify(self.root,'EXAMPLE')


if __name__=='__main__':unittest.main()
