import os
import sys

# Make `import main` resolve to agent/main.py regardless of where pytest is run from.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
