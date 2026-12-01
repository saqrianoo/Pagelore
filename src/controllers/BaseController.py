import os

class BaseController:

    def __init__(self):

        self.base_dir = os.path.dirname( os.path.dirname(__file__) )
        self.database_dir = os.path.join(self.base_dir, "assets", "database")
        # Uploaded files, one folder per project (FILE_KEEP_ORIGINALS).
        self.files_dir = os.path.join(self.base_dir, "assets", "files")
        # Files background jobs still need (uploads, text), one folder per job.
        self.jobs_dir = os.path.join(self.base_dir, "assets", "jobs")

    def get_database_path(self, db_name: str) -> str:
        database_path = os.path.join(self.database_dir, db_name)
        os.makedirs(database_path, exist_ok=True)
        return database_path
