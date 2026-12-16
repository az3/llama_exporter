import unittest
import os
import threading
import urllib.request
from unittest.mock import patch

import llama_exporter


class ApiKeyEnvironmentTests(unittest.TestCase):
    def test_api_key_is_read_from_environment(self):
        with patch.dict(os.environ, {'LLAMA_EXPORTER_API_KEY': 'env-key'}), \
             patch('sys.argv', ['llama_exporter.py']), \
             patch.object(llama_exporter, 'run') as run:
            llama_exporter.main()
        self.assertEqual(run.call_args.kwargs['api_key'], 'env-key')

    def test_command_line_key_takes_precedence(self):
        with patch.dict(os.environ, {'LLAMA_EXPORTER_API_KEY': 'env-key'}):
            args = llama_exporter.build_arg_parser().parse_args(['--api-key', 'cli-key'])
        self.assertEqual(args.api_key, 'cli-key')

    def test_missing_environment_key_keeps_original_default(self):
        with patch.dict(os.environ, {}, clear=True):
            args = llama_exporter.build_arg_parser().parse_args([])
        self.assertEqual(args.api_key, 'NONE')

    def test_empty_environment_key_is_not_replaced(self):
        with patch.dict(os.environ, {'LLAMA_EXPORTER_API_KEY': ''}):
            args = llama_exporter.build_arg_parser().parse_args([])
        self.assertEqual(args.api_key, '')

    def test_environment_key_is_used_for_upstream_requests(self):
        with patch.dict(os.environ, {'LLAMA_EXPORTER_API_KEY': 'env-key'}), \
             patch('urllib.request.urlopen') as urlopen:
            response = urlopen.return_value.__enter__.return_value
            response.read.side_effect = [b'{"data": []}', b'tokens 5\n']
            key = llama_exporter.build_arg_parser().parse_args([]).api_key
            llama_exporter.list_models('http://localhost', key, True, 1)
            llama_exporter.fetch_model_metrics('http://localhost', key, 'model', 1)
        for call in urlopen.call_args_list:
            self.assertEqual(call.args[0].get_header('Authorization'), 'Bearer env-key')


class ModelDiscoveryTests(unittest.TestCase):
    def test_all_models_are_rediscovered_for_each_http_scrape(self):
        with patch.object(llama_exporter, 'list_models', side_effect=[['first'], ['second']]) as discover, \
             patch.object(llama_exporter, 'fetch_model_metrics', return_value='tokens 5\n'):
            server = llama_exporter.MyHttpServer(('127.0.0.1', 0), 'http://localhost', 'key', None, False, 1)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                self.assertEqual(discover.call_count, 0)
                url = 'http://127.0.0.1:%d/metrics' % server.server_port
                with urllib.request.urlopen(url) as response:
                    first = response.read().decode()
                with urllib.request.urlopen(url) as response:
                    second = response.read().decode()
                self.assertIn('tokens{model="first"}', first)
                self.assertIn('tokens{model="second"}', second)
                self.assertEqual(discover.call_count, 2)
            finally:
                server.shutdown()
                thread.join()
                server.server_close()

    def test_discovery_failure_recovers_on_next_scrape(self):
        with patch.object(llama_exporter, 'list_models', side_effect=[OSError('offline'), ['recovered']]), \
             patch.object(llama_exporter, 'fetch_model_metrics', return_value='tokens 5\n'):
            server = llama_exporter.MyHttpServer(('127.0.0.1', 0), 'http://localhost', 'key', None, False, 1)
            try:
                with self.assertLogs(level='ERROR'):
                    failed = llama_exporter.fetch_all_metrics(server.base_url, server.api_key, server.models, server.only_loaded, server.timeout)
                recovered = llama_exporter.fetch_all_metrics(server.base_url, server.api_key, server.models, server.only_loaded, server.timeout)
                self.assertIn('llama_exporter_scrape_success 0\n', failed)
                self.assertIn('llama_exporter_scrape_success 1\n', recovered)
                self.assertIn('tokens{model="recovered"}', recovered)
            finally:
                server.server_close()

    def test_explicit_models_do_not_trigger_discovery(self):
        with patch.object(llama_exporter, 'list_models') as discover, \
             patch.object(llama_exporter, 'fetch_model_metrics', return_value='tokens 5\n'):
            server = llama_exporter.MyHttpServer(('127.0.0.1', 0), 'http://localhost', 'key', ['selected'], False, 1)
            try:
                output = llama_exporter.fetch_all_metrics(server.base_url, server.api_key, server.models, server.only_loaded, server.timeout)
                self.assertIn('tokens{model="selected"}', output)
                discover.assert_not_called()
            finally:
                server.server_close()


class ModelLabelTests(unittest.TestCase):
    def test_escapes_special_characters_in_model_id(self):
        model = 'model\\path"quoted\nnext'
        result = llama_exporter.add_model_label('tokens 5\n', model)
        self.assertEqual(result, 'tokens{model="model\\\\path\\"quoted\\nnext"} 5\n')

    def test_empty_label_set_has_no_leading_comma(self):
        result = llama_exporter.add_model_label('tokens{} 5\n', 'model')
        self.assertEqual(result, 'tokens{model="model"} 5\n')

    def test_existing_labels_and_trailing_comma_are_preserved(self):
        raw = 'tokens{kind="a"} 1\ntokens{kind="b",} 2\ntokens{  } 3\n'
        result = llama_exporter.add_model_label(raw, 'model')
        self.assertEqual(result, 'tokens{kind="a",model="model"} 1\n'
                                 'tokens{kind="b",model="model"} 2\n'
                                 'tokens{  model="model"} 3\n')

    def test_escaped_model_survives_complete_scrape(self):
        with patch.object(llama_exporter, 'fetch_model_metrics', return_value='tokens 5\n'):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', ['a\\n"\nb'], True, 1)
        self.assertIn('tokens{model="a\\\\n\\"\\nb"} 5\n', output)
        self.assertIn('llama_exporter_scrape_success 1\n', output)


class MetricGroupingTests(unittest.TestCase):
    def test_multiple_models_share_metadata_and_group_metric_families(self):
        raw = ('# HELP requests Total requests\n# TYPE requests counter\nrequests 5\n'
               '# HELP latency Latency\n# TYPE latency histogram\n'
               'latency_bucket{le="1"} 3\nlatency_sum 2\nlatency_count 3\n')
        with patch.object(llama_exporter, 'fetch_model_metrics', return_value=raw):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', ['a', 'b'], True, 1)
        self.assertEqual(output.count('# HELP requests '), 1)
        self.assertEqual(output.count('# TYPE latency '), 1)
        self.assertLess(output.index('requests{model="b"}'), output.index('# HELP latency '))
        self.assertLess(output.index('latency_count{model="a"}'), output.index('latency_count{model="b"}'))
        self.assertIn('latency_bucket{le="1",model="b"} 3\n', output)

    def test_conflicting_metadata_is_reported_as_scrape_failure(self):
        responses = ['# HELP requests First\n# TYPE requests gauge\nrequests 1\n',
                     '# HELP requests Second\n# TYPE requests gauge\nrequests 2\n']
        with patch.object(llama_exporter, 'fetch_model_metrics', side_effect=responses), self.assertLogs(level='ERROR'):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', ['a', 'b'], True, 1)
        self.assertEqual(output.count('# HELP requests '), 1)
        self.assertIn('requests{model="a"} 1\n', output)
        self.assertIn('requests{model="b"} 2\n', output)
        self.assertIn('llama_exporter_scrape_success 0\n', output)

    def test_groups_samples_without_metadata(self):
        raw = 'first 1\nsecond 2\n'
        with patch.object(llama_exporter, 'fetch_model_metrics', return_value=raw):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', ['a', 'b'], True, 1)
        self.assertLess(output.index('first{model="b"}'), output.index('second{model="a"}'))


class ScrapeStatusTests(unittest.TestCase):
    def test_discovery_failure_marks_scrape_unsuccessful(self):
        with patch.object(llama_exporter, 'list_models', side_effect=OSError('offline')), self.assertLogs(level='ERROR'):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', None, True, 1)
        self.assertIn('llama_exporter_scrape_success 0\n', output)

    def test_partial_failure_keeps_successful_metrics_and_reports_failure(self):
        with patch.object(llama_exporter, 'fetch_model_metrics', side_effect=['tokens 5\n', OSError('offline')]), self.assertLogs(level='ERROR'):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', ['good', 'bad'], True, 1)
        self.assertIn('tokens{model="good"} 5\n', output)
        self.assertIn('llama_exporter_scrape_success 0\n', output)

    def test_successful_scrape_including_empty_model_list(self):
        with patch.object(llama_exporter, 'list_models', return_value=[]):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', None, True, 1)
        self.assertIn('llama_exporter_scrape_success 1\n', output)

    def test_successful_model_scrape(self):
        with patch.object(llama_exporter, 'fetch_model_metrics', return_value='tokens 5\n'):
            output = llama_exporter.fetch_all_metrics('http://localhost', 'key', ['good'], True, 1)
        self.assertIn('llama_exporter_scrape_success 1\n', output)


if __name__ == '__main__':
    unittest.main()
