import time,unittest
from unittest import mock
import app
class Fast(unittest.TestCase):
 def test_cached_instant_slow_mock(self):
  app._SYSTEM_CACHE.update(t=time.time()-100,data={"version":app.VERSION,"warnings":[]},refreshing=False)
  with mock.patch.object(app,'_system_info_uncached',side_effect=lambda cfg=None:(time.sleep(2),{"version":app.VERSION})[1]):
   t=time.time();r=app.system_info({});self.assertLess(time.time()-t,0.5);self.assertTrue(r['cached']);self.assertIn('updated_at',r)
 def test_shell_updating(self):
  self.assertTrue('Updating system details' in app.PAGE);self.assertTrue('Updated ' in app.PAGE)
if __name__=='__main__':unittest.main()

# reset cache after
