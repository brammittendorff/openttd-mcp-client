import sys, tempfile, unittest
from pathlib import Path
from unittest import mock
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'trainbot'))
import service


class Name(unittest.TestCase):
    def test_a_normal_name_in_the_language_that_is_asked_for(self):
        dutch = {f'{a} {b}' for a in service.FIRST['nl'] for b in service.LAST['nl']}; english = {f'{a} {b}' for a in service.FIRST['en'] for b in service.LAST['en']}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(service, 'CLIENT', Path(d)):
            for game, wish, names in (('english.lng', '', english), ('dutch.lng', '', dutch), ('english.lng', 'nl', dutch), ('dutch.lng', 'en', english)):
                with mock.patch.object(service, 'language', lambda: game): self.assertIn(service.player_name('', wish), names)
            self.assertEqual(service.player_name('Somebody', 'nl'), 'Somebody')
            (Path(d) / 'private.cfg').write_text('[network]\nclient_name = Sanne Bakker\n'); self.assertEqual(service.player_name('', 'en'), 'Sanne Bakker')  # kept


if __name__ == '__main__': unittest.main()
