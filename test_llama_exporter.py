import unittest
from unittest.mock import patch

import llama_exporter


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
