"""Preserve the seasons folder when Last Seen opens an episode list."""


def streamcinema(source):
    marker = '# SC parent-aware history navigation v1'
    if marker in source:
        return source
    old = "        if self.args.get('resume_episode'):\n            resume_browse.request_focus(self.url, self.args['resume_episode'])\n"
    new = """        # SC parent-aware history navigation v1
        if self.args.get('resume_token'):
            resume_browse.request_season_entry(self.url, self.args, home_win)
        elif self.args.get('resume_episode'):
            resume_browse.request_focus(self.url, self.args['resume_episode'])
"""
    if source.count(old) != 1:
        raise ValueError('Incompatible episode focus integration')
    return source.replace(old, new, 1)


def kodiutils(source):
    marker = '"filter_params", "resume_episode", "resume_season", "resume_token"'
    if marker in source:
        return source
    old = '"filter_params", "resume_episode"'
    if source.count(old) != 1:
        raise ValueError('Incompatible plugin URL parameters')
    return source.replace(old, marker, 1)


def item(source):
    marker = "            all_seasons.pop('resume_season', None)"
    if marker in source:
        return source
    old = "            all_seasons.pop('resume_episode', None)\n"
    new = old + marker + "\n            all_seasons.pop('resume_token', None)\n"
    if source.count(old) != 1:
        raise ValueError('Incompatible all seasons context action')
    return source.replace(old, new, 1)
