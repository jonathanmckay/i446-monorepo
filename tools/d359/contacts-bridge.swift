import Contacts
import Foundation

// contacts-bridge: minimal, stable Contacts I/O. No sync logic lives here.
// keep this binary small and unchanging so its one-time TCC grant never
// needs to be re-earned. All merge/matching logic lives in the Python
// orchestrator that calls this as a subprocess.

func requestAccessSync() -> Bool {
    let store = CNContactStore()
    let status = CNContactStore.authorizationStatus(for: .contacts)
    if status == .authorized { return true }
    let sema = DispatchSemaphore(value: 0)
    var granted = false
    store.requestAccess(for: .contacts) { ok, _ in
        granted = ok
        sema.signal()
    }
    sema.wait()
    return granted
}

struct ContactOut: Codable {
    let id: String
    let givenName: String
    let familyName: String
    let organization: String
    let phones: [String: String]   // label -> value, first value per label
    let emails: [String: String]
    let postalAddresses: [String: PostalAddress]
}

struct PostalAddress: Codable {
    let street: String
    let city: String
    let state: String
    let postalCode: String
    let country: String
    let isoCountryCode: String
    let subAdministrativeArea: String?
    let subLocality: String?

    init(_ address: CNPostalAddress) {
        street = address.street
        city = address.city
        state = address.state
        postalCode = address.postalCode
        country = address.country
        isoCountryCode = address.isoCountryCode
        subAdministrativeArea = address.subAdministrativeArea
        subLocality = address.subLocality
    }

    func contactValue() -> CNPostalAddress {
        let address = CNMutablePostalAddress()
        address.street = street
        address.city = city
        address.state = state
        address.postalCode = postalCode
        address.country = country
        address.isoCountryCode = isoCountryCode
        address.subAdministrativeArea = subAdministrativeArea ?? ""
        address.subLocality = subLocality ?? ""
        return address
    }
}

func postalLabel(_ label: String?) -> String {
    switch label {
    case CNLabelHome: return "home"
    case CNLabelWork: return "work"
    case CNLabelOther: return "other"
    default: return label ?? "other"
    }
}

func nativePostalLabel(_ label: String) -> String {
    switch label {
    case "home": return CNLabelHome
    case "work": return CNLabelWork
    case "other": return CNLabelOther
    default: return label
    }
}

enum PostalUpdateError: Error {
    case ambiguousLabel(String)
}

func setPostalAddresses(_ contact: CNMutableContact, _ updates: [String: PostalAddress]?) throws {
    guard let updates = updates else { return }
    var addresses = contact.postalAddresses
    for (label, value) in updates {
        guard addresses.filter({ postalLabel($0.label) == label }).count <= 1 else {
            throw PostalUpdateError.ambiguousLabel(label)
        }
        addresses.removeAll { postalLabel($0.label) == label }
        addresses.append(CNLabeledValue(label: nativePostalLabel(label), value: value.contactValue()))
    }
    contact.postalAddresses = addresses
}

func dumpContacts(identifiers: [String] = []) {
    guard requestAccessSync() else {
        FileHandle.standardError.write("ERROR: Contacts access not granted\n".data(using: .utf8)!)
        exit(1)
    }
    let store = CNContactStore()
    let keys: [CNKeyDescriptor] = [
        CNContactIdentifierKey as CNKeyDescriptor,
        CNContactGivenNameKey as CNKeyDescriptor,
        CNContactFamilyNameKey as CNKeyDescriptor,
        CNContactOrganizationNameKey as CNKeyDescriptor,
        CNContactPhoneNumbersKey as CNKeyDescriptor,
        CNContactEmailAddressesKey as CNKeyDescriptor,
        CNContactPostalAddressesKey as CNKeyDescriptor
    ]
    let request = CNContactFetchRequest(keysToFetch: keys)
    if !identifiers.isEmpty {
        request.predicate = CNContact.predicateForContacts(withIdentifiers: identifiers)
    }
    var out: [ContactOut] = []
    try? store.enumerateContacts(with: request) { contact, _ in
        var phones: [String: String] = [:]
        for p in contact.phoneNumbers {
            let label = p.label.map { CNLabeledValue<CNPhoneNumber>.localizedString(forLabel: $0) } ?? "other"
            if phones[label] == nil { phones[label] = p.value.stringValue }
        }
        var emails: [String: String] = [:]
        for e in contact.emailAddresses {
            let label = e.label.map { CNLabeledValue<NSString>.localizedString(forLabel: $0) } ?? "other"
            if emails[label] == nil { emails[label] = e.value as String }
        }
        var addresses: [String: PostalAddress] = [:]
        for address in contact.postalAddresses {
            let label = postalLabel(address.label)
            if addresses[label] == nil { addresses[label] = PostalAddress(address.value) }
        }
        out.append(ContactOut(
            id: contact.identifier,
            givenName: contact.givenName,
            familyName: contact.familyName,
            organization: contact.organizationName,
            phones: phones,
            emails: emails,
            postalAddresses: addresses
        ))
    }
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    if let data = try? enc.encode(out) {
        FileHandle.standardOutput.write(data)
    }
}

struct ContactUpdate: Codable {
    let id: String?          // nil = create new
    let givenName: String?
    let familyName: String?
    let setPhones: [String: String]?   // label -> value, only fields to set
    let setEmails: [String: String]?
    let setPostalAddresses: [String: PostalAddress]?
}

struct ApplyResult: Codable {
    let id: String
    let created: Bool
    let ok: Bool
    let error: String?
}

func applyUpdates(from path: String) {
    guard requestAccessSync() else {
        FileHandle.standardError.write("ERROR: Contacts access not granted\n".data(using: .utf8)!)
        exit(1)
    }
    guard let data = FileManager.default.contents(atPath: path),
          let updates = try? JSONDecoder().decode([ContactUpdate].self, from: data) else {
        FileHandle.standardError.write("ERROR: could not read/parse \(path)\n".data(using: .utf8)!)
        exit(1)
    }
    let store = CNContactStore()
    var results: [ApplyResult] = []
    for u in updates {
        let saveRequest = CNSaveRequest()
        if let id = u.id, !id.isEmpty {
            let keys: [CNKeyDescriptor] = [
                CNContactGivenNameKey as CNKeyDescriptor,
                CNContactFamilyNameKey as CNKeyDescriptor,
                CNContactPhoneNumbersKey as CNKeyDescriptor,
                CNContactEmailAddressesKey as CNKeyDescriptor,
                CNContactPostalAddressesKey as CNKeyDescriptor
            ]
            guard let existing = try? store.unifiedContact(withIdentifier: id, keysToFetch: keys),
                  let mutable = existing.mutableCopy() as? CNMutableContact else {
                results.append(ApplyResult(id: id, created: false, ok: false, error: "not found"))
                continue
            }
            var phones = mutable.phoneNumbers
            for (label, value) in (u.setPhones ?? [:]) {
                phones.removeAll { $0.label == label }
                phones.append(CNLabeledValue(label: label, value: CNPhoneNumber(stringValue: value)))
            }
            mutable.phoneNumbers = phones
            var emails = mutable.emailAddresses
            for (label, value) in (u.setEmails ?? [:]) {
                emails.removeAll { $0.label == label }
                emails.append(CNLabeledValue(label: label, value: value as NSString))
            }
            mutable.emailAddresses = emails
            do {
                try setPostalAddresses(mutable, u.setPostalAddresses)
                saveRequest.update(mutable)
                try store.execute(saveRequest)
                results.append(ApplyResult(id: id, created: false, ok: true, error: nil))
            } catch {
                results.append(ApplyResult(id: id, created: false, ok: false, error: "\(error)"))
            }
        } else {
            let mutable = CNMutableContact()
            mutable.givenName = u.givenName ?? ""
            mutable.familyName = u.familyName ?? ""
            for (label, value) in (u.setPhones ?? [:]) {
                mutable.phoneNumbers.append(CNLabeledValue(label: label, value: CNPhoneNumber(stringValue: value)))
            }
            for (label, value) in (u.setEmails ?? [:]) {
                mutable.emailAddresses.append(CNLabeledValue(label: label, value: value as NSString))
            }
            do {
                try setPostalAddresses(mutable, u.setPostalAddresses)
                saveRequest.add(mutable, toContainerWithIdentifier: nil)
                try store.execute(saveRequest)
                results.append(ApplyResult(id: mutable.identifier, created: true, ok: true, error: nil))
            } catch {
                results.append(ApplyResult(id: "", created: true, ok: false, error: "\(error)"))
            }
        }
    }
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    if let outData = try? enc.encode(results) {
        FileHandle.standardOutput.write(outData)
    }
}

func deleteContacts(ids: [String]) {
    guard requestAccessSync() else {
        FileHandle.standardError.write("ERROR: Contacts access not granted\n".data(using: .utf8)!)
        exit(1)
    }
    let store = CNContactStore()
    let keys: [CNKeyDescriptor] = [CNContactIdentifierKey as CNKeyDescriptor]
    var results: [ApplyResult] = []
    for id in ids {
        let saveRequest = CNSaveRequest()
        guard let existing = try? store.unifiedContact(withIdentifier: id, keysToFetch: keys),
              let mutable = existing.mutableCopy() as? CNMutableContact else {
            results.append(ApplyResult(id: id, created: false, ok: false, error: "not found"))
            continue
        }
        saveRequest.delete(mutable)
        do {
            try store.execute(saveRequest)
            results.append(ApplyResult(id: id, created: false, ok: true, error: nil))
        } catch {
            results.append(ApplyResult(id: id, created: false, ok: false, error: "\(error)"))
        }
    }
    let enc = JSONEncoder()
    enc.outputFormatting = [.prettyPrinted, .sortedKeys]
    if let outData = try? enc.encode(results) {
        FileHandle.standardOutput.write(outData)
    }
}

let args = CommandLine.arguments
if args.count >= 2 && args[1] == "dump" {
    dumpContacts(identifiers: Array(args.dropFirst(2)))
} else if args.count >= 3 && args[1] == "apply" {
    applyUpdates(from: args[2])
} else if args.count >= 3 && args[1] == "delete" {
    deleteContacts(ids: Array(args[2...]))
} else if args.count >= 2 && args[1] == "check-auth" {
    let status = CNContactStore.authorizationStatus(for: .contacts)
    print(status.rawValue)
} else {
    FileHandle.standardError.write("usage: contacts-bridge dump [id...] | apply <updates.json> | delete <id> [id...] | check-auth\n".data(using: .utf8)!)
    exit(1)
}
