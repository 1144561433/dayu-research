import copy
import importlib.util
import json
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('watchlist_validator', Path(__file__).with_name('validate.py'))
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.data = {'companies': [{'company_id': 'example', 'display_name': '示例公司', 'enabled': True,
                                   'securities': [{'market': 'HK', 'ticker': '01234'}]}]}

    def test_empty_disabled_and_cross_listed_valid(self):
        self.assertEqual(contract.validate_watchlist({'companies': []}), [])
        self.data['companies'][0]['enabled'] = False
        self.data['companies'][0]['securities'].append({'market': 'US', 'ticker': 'EX.A'})
        self.assertEqual(contract.validate_watchlist(self.data), [])
        self.assertEqual(contract.parse_watchlist(json.dumps(self.data))['companies'][0]['securities'][0]['ticker'], '01234')

    def test_disable_only_and_website_roundtrip(self):
        parsed = contract.parse_watchlist('{"disabled":["甲"]}')
        self.assertEqual(parsed['companies'], [])
        parsed['companies'].extend(self.data['companies'])
        self.assertEqual(contract.parse_watchlist(json.dumps(parsed))['disabled'], ['甲'])
        for invalid in (None, '甲', [''], ['甲 ', '乙'], ['甲', '甲'], ['a/b'], [1]):
            with self.subTest(invalid=invalid):
                self.assertTrue(contract.validate_watchlist({'disabled': invalid}))

    def test_wrong_types_missing_fields_and_unknown_properties(self):
        mutations = [lambda c: c.update(enabled='true'), lambda c: c.update(enabled=1),
                     lambda c: c['securities'][0].update(ticker=1234),
                     lambda c: c['securities'][0].update(ticker='1234'),
                     lambda c: c.update(securities=[]), lambda c: c.pop('enabled'),
                     lambda c: c.update(screenshot='obsolete.png'),
                     lambda c: c.update(company_id='../escape'), lambda c: c.update(display_name=' ')]
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                data = copy.deepcopy(self.data)
                mutation(data['companies'][0])
                self.assertTrue(contract.validate_watchlist(data))

    def test_company_and_security_uniqueness_includes_disabled(self):
        other = copy.deepcopy(self.data['companies'][0])
        other['display_name'] = '不同名称但同ID'
        other['securities'] = [{'market': 'US', 'ticker': 'OTHER'}]
        self.data['companies'].append(other)
        self.assertTrue(contract.validate_watchlist(self.data))
        other.update(company_id='different', enabled=False, securities=[{'market': 'HK', 'ticker': '01234'}])
        self.assertTrue(contract.validate_watchlist(self.data))

    def test_duplicate_json_keys_and_invalid_json_rejected(self):
        for text in ('{"companies":[],"companies":[]}', '{"companies":'):
            with self.assertRaises(ValueError):
                contract.parse_watchlist(text)


if __name__ == '__main__':
    unittest.main()
