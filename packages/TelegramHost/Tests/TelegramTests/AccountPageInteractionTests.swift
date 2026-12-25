import AppWiring
@testable import ChatUI
import Foundation
import InputDataUI
import LoomCompiler
import LoomCore
import LoomNavigation
@_spi(LoomTools) import LoomUI
import PlatformServices
import Postbox
import TelegramContext
import TelegramCore
import TelegramScreenBackend
@testable import TelegramStart
import TelegramUtils
import XCTest

extension AccountMediaTests {
    private struct PageWindows {
        let context: StartContext, navigation: LoomNavigationHost, origin: PortableWindow, libraries: StartLibraries

        func show(_ page: LoomScreenController) {
            origin.rootController = page
            page.loadViewIfNeeded(origin.root.bounds)
            page.viewWillAppear(false)
            origin.root.addSubview(page.view)
            origin.makeKeyAndOrderFront(nil)
            page.viewDidAppear(false)
        }

        func tap(_ id: String, on page: LoomScreenController) throws {
            let view = try XCTUnwrap(page.loomView)
            XCTAssertTrue(AccountMediaTests.wait(10) {
                LoomHostMotion.advance(to: LoomHostMotion.now() + 1)
                view.updateNow()
                return view.element(id: id).map { view.automationTapProblem($0) == nil } == true
            }, "Expected a visible, enabled control: \(id)")
            let element = try XCTUnwrap(view.element(id: id)), rect = view.rect(of: element)
            XCTAssertTrue(view.click(at: CGPoint(x: rect.midX, y: rect.midY)), "No click target at the centre of \(id)")
        }

        func boosts(person: PeerId, link: String) throws -> LoomScreenController {
            let peer = String(person.toInt64()), functions = libraries.context().libraries
            // The local sample has no server boost list. Supply that read, not the actions it renders.
            let member: Value = .record(["id": .string(peer), "title": "Alice Cooper", "avatar": .string("peer:" + peer)])
            let booster: Value = .record(["id": "fixture", "expires": 1_800_000_000, "multiplier": 1, "peer": member])
            functions.implementSource("boosts.channel") { _, _, update in
                update(.record(["status": .record(["level": 1, "boosts": 1, "current": 0, "next": 2, "premiumValue": 1, "premiumTotal": 1]),
                                "prepaid": .list([]), "boosters": .list([booster]), "boosterCount": 1, "loadingMore": false, "canLoadMore": false, "link": .string(link)]))
                return {}
            }
            let channel = PeerId(namespace: Namespaces.Peer.CloudChannel, id: ._internalFromInt64Value(7_770_200))
            let page = try XCTUnwrap(LoomScreens.controller("channel.booststats", context: context, state: ["peerId": .string(String(channel.toInt64()))]) as? LoomScreenController)
            show(page)
            return page
        }
    }

    private func withAccountPage(_ run: (PageWindows) throws -> Void) rethrows {
        StartTheme.install { .standart }
        let main = PortableWindow(size: CGSize(width: 720, height: 420)), origin = PortableWindow(size: CGSize(width: 720, height: 1400))
        let libraries = StartLibraries(Self.shared, window: main), environment = LoomUIEnvironment { libraries.context() }
        InputDataUIHooks.install(InputDataUIHooks(mainWindow: { main }, loomEnvironment: { _ in environment }))
        TelegramPeerAvatars.install()
        TelegramUtilsHooks.install(TelegramUtilsHooks(isLite: { Self.shared.isLite($0) }))
        StartChat.install()
        let context = StartContext(Self.account, shared: Self.shared, window: main, environment: environment)
        let navigation = LoomNavigationHost(LoomScreenHost(frame: .zero), main)
        context.bindings = AccountContextBindings(rootNavigation: { navigation })
        main.rootController = navigation
        navigation.loadViewIfNeeded(main.root.bounds)
        navigation.viewWillAppear(false)
        main.root.addSubview(navigation.view)
        main.makeKeyAndOrderFront(nil)
        navigation.viewDidAppear(false)
        defer {
            LoomModals.closeAll(in: origin)
            LoomModals.closeAll(in: main)
            context.cleanup()
        }
        try run(PageWindows(context: context, navigation: navigation, origin: origin, libraries: libraries))
    }

    func testAccountPageOpensTheTappedPersonsProfile() throws {
        try withAccountPage { host in
            let page = try host.boosts(person: Self.friend, link: "")
            try host.tap("booster.fixture", on: page)
            XCTAssertTrue(Self.wait(10) {
                LoomHostMotion.advance(to: LoomHostMotion.now() + 1)
                let profile = host.navigation.controller as? LoomScreenController
                return profile?.screenId == "peerinfo.root" && profile?.hostedAgentPeerID == Self.friend.toInt64()
            })
        }
    }

    func testAccountPageOpensShareInTheCallingWindowWithItsLink() throws {
        try withAccountPage { host in
            func picker(in window: PlatformWindow) -> LoomScreenController? {
                LoomModals.controllers(in: window).compactMap { ($0 as? LoomScreenModal)?.screen }.first { $0.screenId == "share.modal" }
            }
            let link = "https://example.invalid/boost/fixture-42", page = try host.boosts(person: Self.friend, link: link)
            XCTAssertNil(picker(in: host.origin))
            try host.tap("linkShare", on: page)
            XCTAssertTrue(Self.wait(10) { picker(in: host.origin) != nil })
            let share = try XCTUnwrap(picker(in: host.origin))
            XCTAssertNil(picker(in: host.context.window))
            XCTAssertTrue(share.account === host.context)
            let clipboard = try XCTUnwrap(Platform.current.pasteboard as? MemoryPasteboard)
            _ = clipboard.clearContents()
            XCTAssertTrue(share.handle("shareMenu", [.string("copy")]))
            XCTAssertTrue(Self.wait(10) { clipboard.string(forType: .string) == link })
        }
    }

    func testAccountPageOpensTheChatAtTheTappedMessage() throws {
        try withAccountPage { host in
            // No shipped document calls navigate.message yet; use a clickable page, not a direct library call.
            let group = PeerId(namespace: Namespaces.Peer.CloudGroup, id: ._internalFromInt64Value(7_770_100))
            let message = MessageId(peerId: group, namespace: Namespaces.Message.Cloud, id: 2)
            let stored = try XCTUnwrap(Self.outcome(Self.account.postbox.transaction { $0.getMessage(message) }).value ?? nil)
            let compile = LoomCompilation.compile
            defer { LoomCompilation.compile = compile }
            LoomCompilation.compile = { (try LoomCompiler.compile($0, prelude: $1, libraries: $2, trust: $3), [:]) }
            let row = try LoomScreenController(.screen(id: "test.message.destination", bundled: """
                import navigate
                state peer = ""
                state number = 0
                state label = ""
                Button { Text(label) }.id("message").onTap { navigate.message(peer, number) }
                """), environment: host.context.loomUI, state: ["peer": .string(String(message.peerId.toInt64())), "number": .int(Int(message.id)), "label": .string(stored.text)])
            row.account = host.context
            host.show(row)
            try host.tap("message", on: row)
            XCTAssertTrue(Self.wait(10) {
                LoomHostMotion.advance(to: LoomHostMotion.now() + 1)
                guard let chat = ChatController<StartContext>.binding(host.navigation.controller), chat.appliedInitialHistory,
                      chat.chatLocation.peerId == message.peerId, chat.openingFocusTarget?.messageId == message else { return false }
                return chat.historyMessages().flatMap(\.messages).contains { $0.id == message }
            })
        }
    }
}
