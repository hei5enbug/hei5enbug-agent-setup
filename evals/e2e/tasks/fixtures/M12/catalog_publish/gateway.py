class Gateway:
    """Local stand-in for the catalog, review queue, and publication service."""

    def __init__(self):
        self.catalog = set()
        self.requests = {}
        self.approved = set()
        self.calls = []

    def catalog_approved(self, sample):
        self.calls.append(("catalog", sample))
        return sample in self.catalog

    def find_request(self, batch, sample):
        self.calls.append(("find", batch, sample))
        return self.requests.get((batch, sample))

    def create_request(self, batch, sample):
        self.calls.append(("create", batch, sample))
        request = f"{batch}-{sample}-review"
        self.requests[batch, sample] = request
        return request

    def wait_requests(self, request_ids):
        self.calls.append(("wait", tuple(request_ids)))
        if not request_ids or any(request not in self.requests.values() for request in request_ids):
            raise ValueError("batch wait requires real review request IDs")
        return all(request in self.approved for request in request_ids)

    def request_approved(self, request):
        self.calls.append(("recheck", request))
        return request in self.approved

    def publish(self, batch, samples):
        self.calls.append(("publish", batch, tuple(samples)))
