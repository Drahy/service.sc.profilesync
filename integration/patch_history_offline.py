"""Render Last Seen from local metadata without catalogue or artwork requests."""

MARKER = '# SC offline Last Seen v1'


def transform(source):
    newline = '\r\n' if '\r\n' in source else '\n'
    source = source.replace('\r\n', '\n')
    if MARKER in source:
        return source.replace('\n', newline)
    combined = '''                self.response = resume_browse.combined_history_response(
                    _lists, Sc.get, lambda ident: Storage('SCKODIItem-' + ident).data,
                    'Last Seen', ADDON.getLocalizedString(30312),
                    page=int(self.args.get('page', '0')), titles=_titles, details=_details, rate_state=_history_rate)
'''
    combined_new = '''                # SC offline Last Seen v1
                _local_art = resume_browse.prepare_local_history(_lists, _titles, _details)
                try:
                    self.response = resume_browse.combined_history_response(
                        _lists, lambda route: None, lambda ident: Storage('SCKODIItem-' + ident).data,
                        'Last Seen', ADDON.getLocalizedString(30312),
                        page=int(self.args.get('page', '0')), titles=_titles, details=_details,
                        rate_state=_history_rate, local_only=True, local_art=_local_art)
                finally:
                    _local_art.close()
'''
    single = '''                self.response = resume_browse.history_response(
                    history_ids, load_history_detail, lid, ADDON.getLocalizedString(30991),
                    ADDON.getLocalizedString(30312), page=int(self.args.get('page', '0')), titles=titles, details=details, rate_state=_history_rate)
'''
    single_new = '''                _local_art = resume_browse.prepare_local_history(
                    [(lid, history_ids)], {lid: titles}, {lid: details})
                try:
                    self.response = resume_browse.history_response(
                        history_ids, lambda route: None, lid, ADDON.getLocalizedString(30991),
                        ADDON.getLocalizedString(30312), page=int(self.args.get('page', '0')),
                        titles=titles, details=details, rate_state=_history_rate,
                        local_only=True, local_art=_local_art)
                finally:
                    _local_art.close()
'''
    if source.count(combined) != 1 or source.count(single) != 1:
        raise ValueError('Incompatible Stream Cinema Last Seen integration')
    result = source.replace(combined, combined_new, 1).replace(single, single_new, 1)
    compile(result, 'streamcinema.py', 'exec')
    return result.replace('\n', newline)
