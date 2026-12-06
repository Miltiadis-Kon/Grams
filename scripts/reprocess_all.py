import os
import sys
import logging
import time

# Force utf-8 encoding for standard output to prevent logging crashes with Greek characters
if sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')
if sys.stderr.encoding.lower() != 'utf-8':
    sys.stderr.reconfigure(encoding='utf-8')

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from database import RecipeDatabase
from helpers.nutrition import NutritionAnalyzer
from helpers.tagger import AutoTagger
from recipe_processor.pipeline import RecipePipeline
from recipe_processor.context import RecipeContext
import config

script_dir = os.path.dirname(os.path.abspath(__file__))
root_dir = os.path.dirname(script_dir)
log_path = os.path.join(root_dir, "reprocess.log")

logging.basicConfig(
    level=logging.INFO, 
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.FileHandler(log_path, encoding="utf-8"),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)

def main():
    RECIPES_TABLE = getattr(config, "RECIPES_TABLE", "recipes")
    db = RecipeDatabase(RECIPES_TABLE)
    not_added_db = RecipeDatabase("not_added_recipes")
    analyzer = NutritionAnalyzer()
    tagger = AutoTagger()
    
    pipeline = RecipePipeline(db, not_added_db, analyzer, tagger)
    # The head of the pipeline is DeltaCheckHandler. 
    # We want to skip DeltaCheckHandler and go straight to DescriptionParseHandler.
    bypass_head = pipeline._head._next_handler
    
    import argparse
    parser = argparse.ArgumentParser(description="Reprocess recipes in the database.")
    parser.add_argument("--batch-size", type=int, default=0, help="Number of recipes to process. If 0, processes all.")
    args = parser.parse_args()

    logger.info("Fetching recipes to reprocess from database...")
    all_recipes_dict = db.get_all()
    items = list(all_recipes_dict.items())
    if args.batch_size > 0:
        items = items[:args.batch_size]

    logger.info("Starting reprocessing of %d recipes...", len(items))
    reprocessed_count = 0
    
    for idx, (recipe_id, row) in enumerate(items):
        if args.batch_size == 0 and idx > 0 and idx % 30 == 0:
            logger.info("Processed %d recipes. Sleeping for 1 hour to prevent API limits...", idx)
            time.sleep(3600)
            
        name = row.get("name", "")
        url_str = row.get("url", "")
        description = row.get("description", "")
        
        # Build a fresh context
        context = RecipeContext(
            recipe_id=recipe_id,
            url=url_str,
            name=name,
            description=description
        )
        
        logger.info(f"Reprocessing [{reprocessed_count+1}/{len(items)}] - '{recipe_id}'...")
        try:
            # We bypass the DeltaCheckHandler by starting at the next handler
            bypass_head.handle(context)
            reprocessed_count += 1
            # Add a small delay to avoid hitting LLM rate limits immediately
            time.sleep(2)
        except Exception as e:
            logger.error(f"Failed to reprocess {recipe_id}: {e}")
            
    logger.info(f"Reprocess complete. Successfully ran pipeline on {reprocessed_count} recipes.")

if __name__ == "__main__":
    main()
