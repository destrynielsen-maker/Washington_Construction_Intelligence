from .seattle import SeattleCollector
from .bellevue import BellevueCollector
from .benton_county import BentonCountyPermitCollector
from .grant_county import GrantCountyCollector
from .kennewick import KennewickCollector
from .kittitas_county import KittitasCountyPermitCollector
from .liberty_lake import LibertyLakePermitCollector
from .moses_lake import MosesLakeCollector
from .okanogan_county import OkanoganCountyPermitCollector
from .othello import OthelloPermitCollector
from .pasco import PascoPermitCollector
from .richland import RichlandPermitCollector
from .rockford import RockfordCollector
from .spokane_city import SpokaneCityCollector
from .spokane_county import SpokaneCountyCollector
from .tacoma import TacomaCollector
from .vancouver import VancouverCollector
from .yakima_city import YakimaCityCollector
from .yakima_county import YakimaCountyCollector

COLLECTORS = [SeattleCollector(), KennewickCollector(), YakimaCountyCollector(), MosesLakeCollector(), GrantCountyCollector(),
              KittitasCountyPermitCollector(), OkanoganCountyPermitCollector(), PascoPermitCollector(),
              BentonCountyPermitCollector(), LibertyLakePermitCollector(), OthelloPermitCollector(), RichlandPermitCollector(),
              SpokaneCountyCollector(), SpokaneCityCollector(), RockfordCollector(), VancouverCollector(), BellevueCollector(),
              TacomaCollector(), YakimaCityCollector()]
