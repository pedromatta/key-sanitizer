.RECIPEPREFIX = >
PREFIX ?= /usr/local

.PHONY: install uninstall test lint
install:
> install -Dm755 src/key_sanitizer.py $(DESTDIR)$(PREFIX)/bin/key-sanitizer
> install -Dm755 scripts/steam-wrapper.sh $(DESTDIR)$(PREFIX)/bin/key-sanitizer-steam
uninstall:
> rm -f $(DESTDIR)$(PREFIX)/bin/key-sanitizer $(DESTDIR)$(PREFIX)/bin/key-sanitizer-steam
test:
> python3 -m unittest discover -s tests -v
lint:
> shellcheck scripts/steam-wrapper.sh
