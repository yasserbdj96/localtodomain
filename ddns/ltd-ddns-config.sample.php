<?php
// Copy to ltd-ddns-config.php. Best place: one folder ABOVE the folder that serves your website (above public_html).
return [
    'secret'   => 'CHANGE_ME_to_a_long_random_string',   // same value you enter in the LocalToDomain dashboard
    'api_key'  => 'YOUR_OCTENIUM_API_KEY',               // restrict it to your hosting IP in the Octenium panel
    'domain'   => 'YourDomain.com',                                  // your domain name
    'order_id' => '',                                    // leave empty to detect automatically
    'records'  => ['*'],                                 // A records to keep updated. Do NOT add '@' if your website uses it
    'ttl'      => 300,
    'trust_header' => '',                                // e.g. 'HTTP_CF_CONNECTING_IP' if your website sits behind Cloudflare
];
