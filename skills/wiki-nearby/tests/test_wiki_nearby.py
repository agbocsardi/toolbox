import importlib.util
import pathlib
import unittest
from unittest.mock import patch

path = pathlib.Path(__file__).resolve().parents[1] / 'scripts' / 'wiki_nearby.py'
spec = importlib.util.spec_from_file_location('wiki_nearby', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class Response:
    def __init__(self, value, status=200): self.value, self.status_code = value, status
    def raise_for_status(self): pass
    def json(self): return self.value

class WikiNearbyTests(unittest.TestCase):
    def test_coordinates(self):
        self.assertEqual(module.parse_location('52.5, 13.4'), (52.5, 13.4))
        for value in ('91,0', '0,181', 'nan,1', 'nope', '1,2,3'):
            self.assertIsNone(module.parse_location(value))

    @patch.object(module.httpx, 'get')
    def test_geosearch_error_is_not_empty_result(self, get):
        get.return_value = Response({'error': {'code': 'ratelimited'}})
        with self.assertRaises(RuntimeError): module.geosearch(52, 13)

    @patch.object(module.httpx, 'get')
    def test_title_is_url_encoded(self, get):
        get.return_value = Response({'title': 'A/B'})
        module.get_summary('A/B #1')
        self.assertTrue(get.call_args.args[0].endswith('/A%2FB_%231'))

    @patch.object(module, 'get_summary')
    @patch.object(module, 'geosearch')
    def test_results_include_summary_link_and_distance(self, search, summary):
        search.return_value = [{'title':'Example', 'dist':123}]
        summary.return_value = {'extract':'Example text.', 'content_urls':{'desktop':{'page':'https://example.org'}}}
        result = module.wiki_nearby('52,13')
        for text in ('Example', 'Example text.', 'https://example.org', '123m'):
            self.assertIn(text, result)

if __name__ == '__main__': unittest.main()
