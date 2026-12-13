"""Two reviewed company configs → one worksheet → one current → offline page."""
import argparse
import json
import sys
from pathlib import Path


def main():
    if len(sys.argv)>1 and sys.argv[1]=='generate':
        from .generate import main as generate
        return generate(sys.argv[2:])
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    save=sub.add_parser('store');save.add_argument('--project',type=Path,required=True)
    save.add_argument('--candidate',type=Path,required=True);save.add_argument('--review',type=Path,required=True)
    save.add_argument('--expected-current')
    correction = sub.add_parser('mark-correction')
    correction.add_argument('--project', type=Path, required=True)
    correction.add_argument('--company', required=True)
    correction.add_argument('--expected-current', required=True)
    correction.add_argument('--reason', required=True)
    render=sub.add_parser('render');render.add_argument('--current',type=Path,required=True)
    render.add_argument('--sha256',required=True);render.add_argument('--output',type=Path,required=True)
    scope=render.add_mutually_exclusive_group()
    scope.add_argument('--all-saved',action='store_true')
    scope.add_argument('--module',action='append',dest='modules')
    args=p.parse_args()
    if args.command=='store':
        from .current import save
        from .configuration import loads
        result=save(args.project,loads(args.candidate.read_bytes()),loads(args.review.read_bytes()),args.expected_current)
    elif args.command == 'mark-correction':
        from .current import mark_correction
        result = mark_correction(args.project, args.company, args.expected_current, args.reason)
    else:
        from .page import render
        path=render(args.current,args.sha256,args.output,all_saved=args.all_saved,modules=args.modules)
        from hashlib import sha256
        result={'path':str(path),'sha256':sha256(path.read_bytes()).hexdigest()}
    print(json.dumps(result,ensure_ascii=False))

if __name__=='__main__':main()
