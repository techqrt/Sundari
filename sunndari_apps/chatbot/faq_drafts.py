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

DRAFTS = {'customer': CUSTOMER}
