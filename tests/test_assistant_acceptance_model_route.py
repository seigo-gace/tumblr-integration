"""All original operations through the real AI response decoder and owner HTTP path.
Model responses and external service transports are fixtures, not live inference.
"""
import unittest
from tests.assistant_acceptance_support import model_route
from tumblrkit.action_catalog import BY_ID

class ModelRouteAcceptance(unittest.TestCase):
    def test_all_79_model_selected_operations(self):
        from tests.test_assistant_acceptance_account_library_analytics import AccountLibraryAnalyticsAcceptance as A
        from tests.test_assistant_acceptance_discovery_engagement import DiscoveryEngagementAcceptance as D
        from tests.test_assistant_acceptance_publisher_media import PublisherMediaAcceptance as P
        from tests.test_assistant_acceptance_campaign_referral import CampaignReferralAcceptance as C
        suites=((A,A.test_account_01_to_06_through_authenticated_assistant),
                (A,A.test_library_01_to_08_and_analytics_local_results),
                (D,D.test_discovery_01_to_07_actual_store_and_reader),
                (D,D.test_engagement_01_to_07_real_adapter_receipts),
                (P,P.test_publisher_01_to_12_existing_owners),
                (P,P.test_media_01_to_07_actual_ledger_files_and_ffmpeg),
                (C,C.test_campaign_referral_and_remaining_analytics_through_actual_owners))
        with model_route() as seen:
            for cls,test in suites:
                with self.subTest(module=cls.__name__,method=test.__name__):
                    test(self)
            self.assertEqual(seen,set(BY_ID))
