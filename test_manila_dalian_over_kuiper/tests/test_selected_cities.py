"""Legacy reciprocal mode remains available alongside route-based selection."""
import unittest
import csv
from pathlib import Path
import tempfile
from test_traffic_pairing import configured_run_list
from traffic_pairing import load_station_catalog, generate_cross_region_pairing, load_fixed_station_catalog
import network_environment as environment


class SelectedCitiesTest(unittest.TestCase):
    def test_baseline_city_identity_and_reciprocal_flows_are_preserved(self):
        settings = configured_run_list("asia_americas_reciprocal")
        catalog = load_station_catalog()
        original = generate_cross_region_pairing(
            [node for node, row in catalog.items() if row['region'] == 'Asia'],
            [node for node, row in catalog.items() if row['region'] == 'Americas'],
            123456789, 20)
        expected = [(catalog[src]['city'], catalog[dst]['city']) for src, dst in original]
        actual = [(settings['station_catalog'][src]['city'], settings['station_catalog'][dst]['city'])
                  for src, dst in settings['traffic_pairs']]
        self.assertEqual(actual, expected)
        self.assertEqual(settings['num_satellites'], 1584)
        self.assertEqual(settings['num_ground_stations'], 20)
        self.assertEqual(set(settings['station_catalog']), set(range(1584, 1604)))

    def test_fixed_stations_match_the_agreed_twenty_cities(self):
        catalog = load_fixed_station_catalog(1584)
        expected = {
            'São-Paulo', 'Ciudad-de-México-(Mexico-City)', 'Beijing', 'Kinki-M.M.A.-(Osaka)',
            'New-York-Newark', 'Kolkata-(Calcutta)', 'Jakarta', 'Bangalore', 'Wuhan',
            'Thành-Pho-Ho-Chí-Minh-(Ho-Chi-Minh-City)', 'Belo-Horizonte', 'Dallas-Fort-Worth',
            'Suzhou--Jiangsu', 'Washington--D.C.', 'Guadalajara', 'Chittagong', 'Monterrey',
            'Montréal', 'Medellín', 'Kunming',
        }
        self.assertEqual({row['city'] for row in catalog.values()}, expected)
        self.assertEqual(list(catalog), list(range(1584, 1604)))
        kuiper = load_fixed_station_catalog(1156)
        self.assertEqual([row['city'] for row in catalog.values()], [row['city'] for row in kuiper.values()])
        self.assertEqual(list(kuiper), list(range(1156, 1176)))

    def test_invalid_fixed_station_list_is_rejected(self):
        fixed = Path(environment.__file__).with_name('fixed_ground_stations.csv')
        with fixed.open() as source:
            reader = csv.DictReader(source)
            fields, original = reader.fieldnames, list(reader)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'fixed.csv'
            wrong = [dict(row) for row in original]
            wrong[0]['city'] = 'wrong'
            for rows, message in ((original[:-1], 'exactly twenty'),
                                  (original[:-1] + original[:1], 'exactly twenty'),
                                  (wrong, 'city/catalog mismatch')):
                with path.open('w', newline='') as target:
                    writer = csv.DictWriter(target, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(rows)
                with self.assertRaisesRegex(ValueError, message):
                    load_fixed_station_catalog(1584, fixed_file=path)
