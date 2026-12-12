from .base import CollectionHold
from .seattle import SeattleCollector
from .bellevue import BellevueCollector
from .benton_county import BentonCountyPermitCollector
from .everett import EverettCollector
from .grant_county import GrantCountyCollector
from .kennewick import KennewickCollector
from .kittitas_county import KittitasCountyPermitCollector
from .liberty_lake import LibertyLakePermitCollector
from .moses_lake import MosesLakeCollector
from .okanogan_county import OkanoganCountyPermitCollector
from .othello import OthelloPermitCollector
from .pasco import PascoPermitCollector
from .pierce_county import PierceCountyCollector
from .redmond import RedmondPermitCollector
from .richland import RichlandPermitCollector
from .rockford import RockfordCollector
from .spokane_city import SpokaneCityCollector
from .spokane_county import SpokaneCountyCollector
from .tacoma import TacomaCollector
from .vancouver import VancouverCollector
from .yakima_city import YakimaCityCollector
from .yakima_county import YakimaCountyCollector

# Keep the verified implementations available while these source-access holds are in effect.
PASCO_ISSUED_HOLD = CollectionHold(
    PascoPermitCollector.name, PascoPermitCollector.source_url, PascoPermitCollector.freshness_days,
    "Automated collection paused after the City of Pasco guest issued-permit search returned HTTP 403. "
    "Previously verified issued permits remain available. A City-approved recurring export or another "
    "authorized issued-records source is required before collection resumes.",
)
SPOKANE_CITY_HOLD = CollectionHold(
    SpokaneCityCollector.name, SpokaneCityCollector.source_url, SpokaneCityCollector.freshness_days,
    "Automated collection paused pending written City permission. The verified report covers "
    "2026-11-15 through 2026-11-22, with the latest qualifying issue on 2026-11-19. The previous "
    "linked report ends 2026-08-02. No Spokane City permits have been published.",
)
YAKIMA_CITY_HOLD = CollectionHold(
    YakimaCityCollector.name, "https://opendata.yakimawa.gov/pages/permits", YakimaCityCollector.freshness_days,
    "Automated collection paused pending a City-approved recurring export. The retained City snapshot "
    "was collected 2026-12-08 using the 2026-11-01 through 2026-12-08 search window. Its latest verified "
    "qualifying issue is 2026-12-04. Yakima County remains separate.",
)

COLLECTORS = [SeattleCollector(), KennewickCollector(), YakimaCountyCollector(), MosesLakeCollector(), GrantCountyCollector(),
              KittitasCountyPermitCollector(), OkanoganCountyPermitCollector(), PASCO_ISSUED_HOLD,
              BentonCountyPermitCollector(), LibertyLakePermitCollector(), OthelloPermitCollector(), RichlandPermitCollector(),
              SpokaneCountyCollector(), SPOKANE_CITY_HOLD, RockfordCollector(), VancouverCollector(), BellevueCollector(),
              TacomaCollector(), YAKIMA_CITY_HOLD, PierceCountyCollector(), EverettCollector(), RedmondPermitCollector()]
