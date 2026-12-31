#
#
#

from copy import deepcopy
from unittest import TestCase
from unittest.mock import Mock, patch

from helpers import UNMANAGED, with_managed_by, without_managed_by

from octodns.provider import SupportsException
from octodns.record import Record
from octodns.zone import Zone

from octodns_linode import LinodeProvider

MANAGED = ({}, {'included': ['test']})
SRV_MSG = 'Linode only supports SRV records'
CAA_MSG = 'CAA "flags" are not supported'
TTL_MSG = 'ttl 301 is not supported'
# only reachable from live data with a dot in the protocol
NESTED = '_sip._tcp.office'


class TestLinodeProviderUnmanaged(TestCase):
    def _provider(self, strict_supports, nested_srv=True):
        provider = LinodeProvider(
            'test', 'token', strict_supports=strict_supports
        )
        client = Mock()
        client.domains.return_value = [{'id': 1, 'domain': 'unit.tests'}]
        # live, differing copies of the records
        client.records.return_value = [
            {
                'id': 2,
                'type': 'CAA',
                'name': 'caa',
                'ttl_sec': 300,
                'tag': 'issue',
                'target': 'live.tests',
            },
            {
                'id': 3,
                'type': 'SRV',
                'name': '',
                'service': '_sip',
                'protocol': '_tcp.office',
                'ttl_sec': 300,
                'priority': 1,
                'weight': 1,
                'port': 1,
                'target': 'live.unit.tests',
            },
            {
                'id': 4,
                'type': 'CAA',
                'name': 'sub',
                'ttl_sec': 300,
                'tag': 'issue',
                'target': 'live.tests',
            },
        ]
        if not nested_srv:
            del client.records.return_value[1]
        provider._client = client
        return provider

    def _caa(self, octodns, name='caa', sub_zones=[]):
        data = {
            'ttl': 301,
            'type': 'CAA',
            'value': {'flags': 128, 'tag': 'issue', 'value': 'ca.tests'},
            'octodns': octodns,
        }
        return self._zone(name, data, sub_zones)

    def _srv(self, octodns, ttl=301):
        data = {
            'ttl': ttl,
            'type': 'SRV',
            'value': {
                'priority': 2,
                'weight': 2,
                'port': 2,
                'target': 'foo.unit.tests.',
            },
            'octodns': octodns,
        }
        return self._zone(NESTED, data)

    def _zone(self, name, data, sub_zones=[]):
        zone = Zone('unit.tests.', sub_zones)
        record = Record.new(zone, name, data, lenient=True)
        zone.add_record(record, lenient=True)
        # something for the target to do regardless
        zone.add_record(
            Record.new(
                zone, 'other', {'ttl': 3600, 'type': 'A', 'value': '2.3.4.5'}
            )
        )
        return zone, record

    def _plan(self, provider, zone):
        with patch.object(provider.log, 'warning') as warning:
            plan = provider.plan(zone)
        return plan, [c.args for c in warning.call_args_list]

    def _changes(self, plan):
        return sorted(
            (c.__class__.__name__, c.record.name) for c in plan.changes
        )

    def _desired_record(self, plan, name):
        return next((r for r in plan.desired.records if r.name == name), None)

    @with_managed_by()
    def test_unmanaged(self):
        for octodns in UNMANAGED:
            for factory, deleted in ((self._caa, [4]), (self._srv, [2, 4])):
                with self.subTest(octodns=octodns, factory=factory.__name__):
                    # deleting a live SRV with such a name fails, so only have
                    # one when it's the record that's to be left alone
                    provider = self._provider(
                        strict_supports=True, nested_srv=factory == self._srv
                    )
                    zone, record = factory(octodns)
                    before = deepcopy(record.data)

                    plan, warnings = self._plan(provider, zone)

                    self.assertEqual([], warnings)
                    self.assertIsNotNone(
                        self._desired_record(plan, record.name)
                    )
                    self.assertNotIn(
                        record.name, [c.record.name for c in plan.changes]
                    )
                    provider.apply(plan)
                    client = provider._client
                    self.assertEqual(
                        deleted,
                        sorted(
                            c.args[1]
                            for c in client.record_delete.call_args_list
                        ),
                    )
                    client.record_create.assert_called_once()
                    self.assertEqual(
                        'other', client.record_create.call_args.args[1]['name']
                    )
                    self.assertEqual(before, record.data)

    @with_managed_by()
    def test_managed_caa(self):
        for octodns in MANAGED:
            with self.subTest(octodns=octodns):
                provider = self._provider(strict_supports=False)
                zone, record = self._caa(octodns)
                before = deepcopy(record.data)

                plan, warnings = self._plan(provider, zone)

                self.assertEqual(2, len(warnings))
                self.assertIn(CAA_MSG, warnings[0][1])
                self.assertIn(TTL_MSG, warnings[1][1])
                got = self._desired_record(plan, 'caa')
                self.assertEqual(3600, got.ttl)
                self.assertEqual(0, got.values[0].flags)
                self.assertIn(('Update', 'caa'), self._changes(plan))
                self.assertEqual(before, record.data)
                self.assertEqual(128, record.values[0].flags)

                provider = self._provider(strict_supports=True)
                with self.assertRaises(SupportsException) as ctx:
                    provider.plan(zone)
                self.assertIn(CAA_MSG, str(ctx.exception))

    @with_managed_by()
    def test_managed_srv(self):
        for octodns in MANAGED:
            with self.subTest(octodns=octodns):
                provider = self._provider(strict_supports=False)
                zone, _ = self._srv(octodns)

                plan, warnings = self._plan(provider, zone)

                self.assertEqual(1, len(warnings))
                self.assertIn(SRV_MSG, warnings[0][1])
                self.assertEqual('omitting record', warnings[0][2])
                self.assertIsNone(self._desired_record(plan, NESTED))
                self.assertIn(('Delete', NESTED), self._changes(plan))

                provider = self._provider(strict_supports=True)
                with self.assertRaises(SupportsException) as ctx:
                    provider.plan(zone)
                self.assertIn(SRV_MSG, str(ctx.exception))

    @with_managed_by()
    def test_sub_zone_name(self):
        for strict_supports, octodns in [(True, c) for c in UNMANAGED] + [
            (False, c) for c in MANAGED
        ]:
            # one check each, so that both re-adds are covered on their own
            for ttl, flags in ((301, 0), (300, 128)):
                with self.subTest(octodns=octodns, ttl=ttl, flags=flags):
                    provider = self._provider(strict_supports)
                    data = {
                        'ttl': ttl,
                        'type': 'CAA',
                        'value': {
                            'flags': flags,
                            'tag': 'issue',
                            'value': 'ca.tests',
                        },
                        'octodns': octodns,
                    }
                    zone, _ = self._zone('sub', data, ['sub'])

                    plan, _ = self._plan(provider, zone)

                    got = self._desired_record(plan, 'sub')
                    self.assertEqual(0, got.values[0].flags)
                    self.assertIn(got.ttl, (300, 3600))

    def test_old_core(self):
        with without_managed_by():
            for octodns in UNMANAGED:
                for factory, msg in (
                    (self._caa, CAA_MSG),
                    (self._srv, SRV_MSG),
                ):
                    with self.subTest(
                        octodns=octodns, factory=factory.__name__
                    ):
                        zone, record = factory(octodns)

                        provider = self._provider(strict_supports=True)
                        with self.assertRaises(SupportsException) as ctx:
                            provider.plan(zone)
                        self.assertIn(msg, str(ctx.exception))

                        provider = self._provider(strict_supports=False)
                        plan, warnings = self._plan(provider, zone)
                        self.assertIn(msg, warnings[0][1])
                        self.assertEqual(
                            factory == self._caa,
                            self._desired_record(plan, record.name) is not None,
                        )
