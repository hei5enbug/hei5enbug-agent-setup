def add_memory_parser(commands):
    memory = commands.add_parser("memory-sweep")
    memory.add_argument("--mode", choices=("off", "log", "on"), default="log")
    memory.add_argument("--initiator", required=True)
    memory.add_argument("--session-id", required=True)
    memory.add_argument("--lock-fd", type=int)


def command_memory_sweep(*args, **kwargs):
    from refresh_memory import command_memory_sweep as sweep

    return sweep(*args, **kwargs)


def dispatch_memory_sweep(args):
    command_memory_sweep(args.mode, args.initiator, args.session_id, lock_fd=args.lock_fd)
    return 0
