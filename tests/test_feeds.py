import tempfile, unittest, xml.etree.ElementTree as ET
from pathlib import Path
from washington_permits.models import Permit
from washington_permits.feeds import write_all_feeds

class FeedTests(unittest.TestCase):
    def test_xml(self):
        p=Permit(state="WA",jurisdiction="Seattle",permit_number="1",issued_date="2026-08-01",classification="COMMERCIAL",qualifies=True,score=40)
        with tempfile.TemporaryDirectory() as d:
            out=Path(d); write_all_feeds(out,[p],"https://example.test/")
            for f in ["new-construction.xml","single-family.xml","multifamily.xml","commercial.xml","top-opportunities.xml"]:
                ET.parse(out/f)

    def test_equal_date_and_score_use_the_same_order_after_reload(self):
        permits = [Permit(state='WA', jurisdiction='Pasco', permit_number=number, issued_date='2026-11-25',
                          classification='SINGLE_FAMILY', qualifies=True, score=20)
                   for number in ('B26-1325', 'B26-1329')]
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for records in (permits, list(reversed(permits))):
                write_all_feeds(folder, records, 'https://example.test/')
                root = ET.parse(folder / 'single-family.xml')
                self.assertEqual([node.text for node in root.findall('./channel/item/guid')],
                                 ['WA|pasco|b26-1329', 'WA|pasco|b26-1325'])

if __name__=="__main__": unittest.main()
