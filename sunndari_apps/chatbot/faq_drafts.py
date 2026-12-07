"""Starter FAQ entries, written from how the system really behaves (the booking, payment, cancel and promo code code). They are
DRAFTS: the seed command creates them switched off, and nothing is said to a customer until someone reads each one in Django admin,
corrects it if the business rule differs, and switches it on. (topic, title, answer), in the order shown to the admin."""

CUSTOMER = [
    ('how-to-book', 'How do I book an artist?',
     'Find an artist and open their page, choose a package (and any add-ons), pick a date and a start time the artist is free, and choose where '
     'the service happens. Confirm the booking and pay online. The booking reaches the artist once it is paid, and the artist then accepts it.'),
    ('start-times', 'Which start times can I choose?',
     'Appointments start on the hour or the half hour (for example 10:00 or 10:30). The app shows the start times the artist is free.'),
    ('service-modes', 'Home visit, in-salon or event: what is the difference?',
     'Home Visit: the artist comes to your address, and the artist may charge for travel to your city. In-Salon: you go to the artist\'s salon. '
     'On-Site Event: the artist works at the venue of your event. Each artist\'s page shows which of these they offer.'),
    ('price-breakdown', 'What does a booking cost?',
     'The price is the package price, plus any add-ons you choose, plus the artist\'s travel charge for a Home Visit. Sundari does not add a separate '
     'fee for you on top. The total is shown before you pay.'),
    ('how-to-pay', 'How do I pay?',
     'You pay online in the app when you book. You can pay the full amount, or choose the advance option, where 20% of the total is paid online and '
     'the rest is paid directly to the artist.'),
    ('unpaid-booking', 'What happens if I do not pay?',
     'A booking that is not paid is cancelled automatically after about 15 minutes, and its time is released for others.'),
    ('cancel-booking', 'How do I cancel a booking?',
     'Open the booking and cancel it any time before the artist has arrived or the service has started. After that, only the artist or support can end it. '
     'If you had paid, the payment is refunded and you get a notification.'),
    ('refund', 'When do I get my refund?',
     'A refund is requested as soon as a paid booking is cancelled, and it goes back to the payment method you used. If it cannot go through automatically, '
     'the Sundari team completes it and you are notified. How soon your bank shows it depends on your bank.'),
    ('promo-codes', 'How do promo codes work?',
     'Enter a promo code when you pay. It takes a percentage off the booking total, and the app shows the new amount before you pay. A code can be used once per '
     'customer, and some have an end date or a limit on total uses. Promo codes cannot be used with the advance option, when paying several bookings together, '
     'or together with coins. If a booking paid with a code is cancelled and refunded, you can use the code again.'),
    ('coins', 'What are coins?',
     'You earn cashback coins when a booking is completed (once per booking). You can use coins towards the payment of a later booking. Coins used on a '
     'booking that is then cancelled are given back.'),
    ('reschedule', 'Can the time of my booking change?',
     'The artist can ask to move a booking to another time. You receive the request in the app and can accept or reject it.'),
    ('pins', 'What are the start and completion PINs?',
     'For safety, the service starts with a PIN. The app shows you a start PIN, which you give to the artist so they can start the service. When the artist '
     'finishes, the app shows you a completion PIN, which you give to the artist to complete the booking.'),
    ('no-show', 'What if the artist or I do not turn up?',
     'If nobody starts the service within 2 hours after the booking\'s start time, the booking is marked as missed automatically. For anything about a payment on '
     'a missed booking, contact support.'),
    ('reviews', 'How do I review an artist?',
     'After a booking is completed you can rate the artist from 1 to 5 stars and write a comment, from the booking.'),
    ('portfolio', 'Why can I not see all of an artist\'s photos?',
     'Only photos and videos that Sundari has reviewed and approved are shown on an artist\'s page.'),
    ('add-ons', 'What are add-ons?',
     'Add-ons are extras an artist offers on top of a package. Each has its own price and time, and you choose them when you book.'),
    ('chat-with-artist', 'Can I message my artist?',
     'Yes. Once a booking is confirmed, and while it is in progress, you can chat with the artist about that booking from the booking page.'),
    ('artist-not-found', 'Why can I not find a particular artist?',
     'Artists appear only when Sundari has approved them and they are accepting bookings. An artist who has paused bookings or is not yet approved is not shown.'),
    ('support', 'How do I contact support?',
     'Open the Help section of the app to chat with support, or raise a ticket for a booking or payment problem. You can attach screenshots to a ticket.'),
    ('sign-in', 'How do I sign in?',
     'Sign in with your phone number and the one-time code (OTP) sent to you by SMS. The app may also offer other sign-in options.'),
    ('delete-account', 'How do I delete my account?',
     'You can delete your account from your profile when you have no unfinished bookings. The account is switched off, and you can come back later with the '
     'same phone number.'),
]

ARTIST = [
    ('how-to-start', 'How do I get started as an artist?',
     'Sign up with your phone number and the one-time code (OTP), choosing the artist option. Then complete your profile: basic info (name, bio, city), your base '
     'address, at least one active package, your weekly availability and the kinds of places you work, your registration details (display name, date of birth, '
     'work type), at least one work-sample photo for Sundari to review, an ID document, your payout bank account, and the partner agreement. When everything is '
     'done, submit your profile for review.'),
    ('approval', 'How does approval work?',
     'After you submit, Sundari\'s team reviews your profile, work samples and ID document. Your ID document must be verified before a profile can be approved. '
     'You are notified of the decision. If a profile needs changes you see the message from the team, can correct things and submit again. Approval is the '
     'team\'s decision; nobody can promise it in advance.'),
    ('registration-fee', 'What is the registration fee?',
     'There is a one-time registration fee, shown in the app before you pay. A promo code, if you have one, takes a percentage off the fee; each code can be used '
     'once by an artist and may have dates or a limit, and a 100% code makes the fee free. Artists approved before the fee existed, or whose fee Sundari has waived, '
     'do not pay it. If a profile is rejected, the fee is returned and you pay again when you resubmit.'),
    ('going-live', 'Why can customers not see or book me yet?',
     'Customers see and book you only when all of these are true: your profile is approved, your registration fee is paid (or waived), and your bookings are '
     'switched on and have not been switched off by Sundari. Approval alone does not make you visible.'),
    ('bookings-switch', 'How do I pause or resume bookings?',
     'You can switch new bookings off at any time; bookings you already have are not affected. Switching them on needs an approved profile and a settled '
     'registration fee. If Sundari switched your bookings off, only Sundari can switch them back on.'),
    ('packages', 'How do packages work?',
     'A package is a service you sell: a name, a price (at least \u20b9500), a duration, optionally a makeup type, up to 10 brands and what is included. You need at '
     'least one active package. Customers see only your active packages.'),
    ('add-ons', 'What are add-ons?',
     'Add-ons are extras you offer on top of a package, each with its own price and time, and each linked to the packages it applies to. Customers choose them when '
     'they book.'),
    ('portfolio-review', 'Why is my photo or video not shown to customers?',
     'Everything you upload to your portfolio starts as pending. Sundari\'s team reviews it, and customers see only approved items. A video is first processed '
     'in the background and can only be approved once it is ready. Work samples you add during sign-up are for the team\'s review only and are never shown to customers.'),
    ('availability', 'How do I set when I am available?',
     'Set your weekly working hours and the kinds of places you work, and block days or times when you are not free. Customers can book start times on the hour or '
     'the half hour that fit your hours, your existing bookings and your travel time.'),
    ('service-areas', 'How do service areas and travel charges work?',
     'Add the cities you travel to and choose a travel charge for each: free, a fixed amount per visit, or per kilometre. The charge applies to Home Visit bookings. '
     'If you have not set any service area, there is no restriction and no travel charge.'),
    ('salons', 'How do I take In-Salon bookings?',
     'Add your salon address with its map location. A customer booking In-Salon chooses one of your salons, and the booking keeps that salon as it was when it was '
     'booked, even if you later edit or remove it.'),
    ('new-booking', 'How do I get and accept a booking?',
     'A booking reaches you once the customer has paid, and you get a notification. You accept or decline it. You cannot accept while your bookings are switched off '
     'or your profile is not live.'),
    ('home-visit-day', 'How does a Home Visit or event booking day work?',
     'Mark that you are on your way, then that you have arrived: the customer then gets a start PIN, which you enter to start the service. When you finish, tap complete '
     'service, upload the photo of the finished work the app asks for, and the customer gives you the completion PIN to complete the booking.'),
    ('salon-day', 'How does an In-Salon booking day work?',
     'An In-Salon booking has no on-my-way or arrived step. Use start service (possible within 2 hours of the booking\'s start time), enter the customer\'s start PIN, '
     'and complete the booking the same way as other bookings.'),
    ('advance-balance', 'What about bookings with an advance payment?',
     'The customer can pay a part of the total online as an advance, and the rest directly to you after the service. After the service you tell Sundari in the app '
     'whether you received the balance.'),
    ('earnings', 'How is my earning worked out?',
     'Sundari keeps a commission, a percentage set for your account that you can see in your profile, from each booking, and you earn the rest of the booking price. '
     'When a customer uses a promo code, Sundari covers the discount: your earning is still worked out on the full price.'),
    ('cancellations', 'What happens if a booking is cancelled?',
     'A customer can cancel until you arrive or the service starts, and you can cancel a confirmed booking before you arrive. When a paid booking is cancelled, the '
     'customer\'s payment is refunded.'),
    ('reschedule', 'Can I change the time of a booking?',
     'You can ask the customer to move a booking to another time from the booking. They accept or reject the request, and you can withdraw it while it is waiting.'),
    ('no-show', 'What if nobody turns up?',
     'If nobody starts the service within 2 hours after the booking\'s start time, the booking is marked as missed automatically.'),
    ('reviews', 'Reviews and ratings',
     'Customers can review you after a completed booking, and you can reply to a review. You can also rate a customer after a completed booking; that rating is private '
     'to artists.'),
    ('payout-account', 'How do I add my payout account?',
     'Add your bank account details (and optionally a UPI id) in your profile. Sundari verifies them, and any change to the details sends the account for verification '
     'again. Your account number is stored encrypted and shown masked.'),
    ('brand-request', 'A brand I use is missing from the list',
     'You can send Sundari a request to add the brand, and the team reviews it. Packages can also list brand names you type.'),
    ('share-link', 'How do I share my profile?',
     'Use the share option in your profile to get a link to your public page. The page shows only public information of approved artists.'),
    ('support', 'How do I contact support?',
     'Open the Help section of the app to chat with support, or raise a ticket for a booking, payment or account problem. You can attach screenshots to a ticket.'),
    ('delete-account', 'How do I delete my account?',
     'You can delete your account when you have no unfinished bookings. Your profile is hidden from customers, and you can come back later with the same phone number.'),
]

DRAFTS = {'customer': CUSTOMER, 'artist': ARTIST}
