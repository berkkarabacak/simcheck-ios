"""Use UIKit's safe area for the generated Capacitor test host."""
from pathlib import Path


def fit_webview(folder):
    delegate = Path(folder) / 'AppDelegate.swift'
    source = delegate.read_text(encoding='utf-8')
    anchor = '// Override point for customization after application launch.'
    if source.count(anchor) != 1:
        raise ValueError('Review the new iOS app delegate template')
    delegate.write_text(source.replace(anchor, """// Keep fixed web headers out of the status bar and camera cutout.
        guard let window = self.window, let app = window.rootViewController else { return false }
        let host = UIViewController()
        host.view.backgroundColor = .systemBackground
        window.rootViewController = host
        host.addChild(app)
        let content = app.view!
        content.translatesAutoresizingMaskIntoConstraints = false
        host.view.addSubview(content)
        let guide = host.view.safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            content.topAnchor.constraint(equalTo: guide.topAnchor),
            content.bottomAnchor.constraint(equalTo: guide.bottomAnchor),
            content.leadingAnchor.constraint(equalTo: guide.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: guide.trailingAnchor)
        ])
        app.didMove(toParent: host)"""), encoding='utf-8')
