"""无线地址和跨线程任务回归测试。"""
import unittest
from services.task_service import TaskService
from views.wireless_view import endpoint, discover


class WorkspaceServicesTests(unittest.TestCase):
    def test_endpoint(self):
        self.assertEqual(endpoint("192.168.0.55"), "192.168.0.55:5555")
        for host in ("1.1.1.1", "127.0.0.1", "10.0.0.1:0", "10.0.0.1:65536", "-s"):
            with self.assertRaises(ValueError):
                endpoint(host)

    def test_discovery(self):
        data = "adb-x _adb-tls-pairing._tcp 10.1.1.8:3333\nadb-y _adb-tls-connect._tcp 10.1.1.8:4444"
        self.assertEqual(discover(data), [("配对","10.1.1.8:3333"),("连接","10.1.1.8:4444")])

    def test_jobs(self):
        events = []
        jobs = TaskService()
        key = jobs.begin("测试", lambda:events.append("cancel"), lambda:events.append("retry"), events.append)
        jobs.update(key,100)
        jobs.control(key,"pause")
        jobs.control(key,"pause")
        jobs.control(key,"cancel")
        jobs.finish(key,False)
        jobs.finish(key,True)
        self.assertLess(jobs.rows()[0][1].percent,100)
        jobs.control(key,"retry")
        self.assertEqual(events,[True,False,"cancel","retry"])
        jobs.clear()
        self.assertEqual(jobs.rows(),[])
