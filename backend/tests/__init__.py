"""测试约定：整个测试会话使用独立的临时数据库，避免污染运行期数据。"""
import os
import tempfile

os.environ["WORKBENCH_DB"] = os.path.join(
    tempfile.mkdtemp(prefix="workbench-test-"), "test.sqlite3"
)
