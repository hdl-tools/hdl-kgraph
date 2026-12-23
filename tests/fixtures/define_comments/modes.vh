`define MODE_RD     5'b0_0000
`define MODE_PGM    5'b0_0010   // trailing comment on a plain value
`define MODE_LT_RD  `MODE_RD    // nested use with a trailing comment
`define MODE_HT_RD  5'b0_1100   /* block comment */
`define MODE_URL    "http://example.invalid/a"  // a `//` in a string stays
