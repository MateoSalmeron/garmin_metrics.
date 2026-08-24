from dataclasses import dataclass
from pathlib import Path

BASE_DIR    = Path(__file__).parent
DATA_DIR    = BASE_DIR / "data"
PROMPTS_DIR = BASE_DIR / "ai" / "prompts"
USERS_FILE  = BASE_DIR / "users.json"


@dataclass
class UserPaths:
    user_id: int

    @property
    def root(self) -> Path:
        return DATA_DIR / "users" / str(self.user_id)

    @property
    def activities_dir(self) -> Path:
        return self.root / "activities"

    @property
    def metrics_dir(self) -> Path:
        return self.root / "metrics"

    @property
    def current_metrics(self) -> Path:
        return self.metrics_dir / "current.json"

    @property
    def training_plans_dir(self) -> Path:
        return self.root / "plans" / "training"

    @property
    def diet_plans_dir(self) -> Path:
        return self.root / "plans" / "diet"

    @property
    def analysis_dir(self) -> Path:
        return self.root / "plans" / "analysis"

    @property
    def races_dir(self) -> Path:
        return self.root / "races"

    @property
    def history_dir(self) -> Path:
        return self.root / "history"

    @property
    def profile_file(self) -> Path:
        return self.root / "profile.json"

    @property
    def journal_file(self) -> Path:
        return self.root / "journal.json"

    @property
    def conversation_file(self) -> Path:
        return self.root / "conversation.json"

    @property
    def current_plan(self) -> Path:
        return self.training_plans_dir / "current.txt"

    @property
    def pending_plan(self) -> Path:
        return self.training_plans_dir / "pending.txt"

    @property
    def current_diet(self) -> Path:
        return self.diet_plans_dir / "current.txt"

    @property
    def current_analysis(self) -> Path:
        return self.analysis_dir / "current.txt"

    def ensure_dirs(self) -> None:
        for d in [
            self.activities_dir,
            self.metrics_dir,
            self.training_plans_dir,
            self.diet_plans_dir,
            self.analysis_dir,
            self.races_dir,
            self.history_dir,
        ]:
            d.mkdir(parents=True, exist_ok=True)


def get_user_paths(user_id: int) -> UserPaths:
    paths = UserPaths(user_id)
    paths.ensure_dirs()
    return paths
