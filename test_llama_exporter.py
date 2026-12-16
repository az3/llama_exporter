import unittest
import threading
import urllib.request
from unittest.mock import patch

import llama_exporter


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
