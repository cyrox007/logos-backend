"""Explicit operator invocation of due schedules. No service is installed."""
import argparse
import json
from database import Database
from components.editorial_workflow import run_due_schedules

def main():
    parser=argparse.ArgumentParser(description="Execute due, previously approved and explicitly scheduled publication versions.")
    parser.add_argument('--execute',action='store_true',help='Explicitly execute due items in the configured database')
    parser.add_argument('--limit',type=int,default=20,help='Maximum due items (1–100)')
    args=parser.parse_args()
    if not args.execute:parser.error('Explicit --execute is required; check the target database first')
    with Database.connect_database(editor=True) as db,db.begin():
        results=run_due_schedules(db,limit=args.limit)
    print(json.dumps([{'publication_id':str(pid),'result':status} for pid,status in results],ensure_ascii=False))

if __name__=='__main__':main()
