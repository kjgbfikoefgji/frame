import sys
import unittest
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent))

import main


class CatalogOptimizationTests(unittest.TestCase):
    def test_normalize_game_record_populates_cached_metrics(self):
        item = {
            'game_name': 'Minecraft',
            'title': 'Minecraft',
            'slug': 'minecraft',
            'game_slug': 'minecraft',
            'release': '2020-01-01',
            'rating': '9.0',
            'price_label': '500 грн',
            'price_tier': 'Платні',
            'genre': 'Інді',
            'category': 'Огляди',
            'summary': 'Проста ігрова історія для тесту.',
        }

        normalized = main.normalize_game_record(item)

        self.assertIn('data_quality_score', normalized)
        self.assertIn('popularity_score', normalized)
        self.assertIn('price_bucket', normalized)
        self.assertEqual(normalized['data_quality_score'], main.visible_data_quality_score(normalized))
        self.assertEqual(normalized['popularity_score'], main.popularity_value(normalized))


if __name__ == '__main__':
    unittest.main()
