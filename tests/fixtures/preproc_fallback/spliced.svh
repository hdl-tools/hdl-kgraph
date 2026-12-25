// Included by spliced.sv.
`ifdef FAST
  fast_leaf h (.ca(ca), .cb(cb), .d(d), .q(q));
`else
  leaf h (.ca(ca), .cb(cb), .d(d), .q(q));
`endif
  case (1)
    1:
`ifdef RING
      fast_leaf r (
`else
      leaf r (
`endif
        .ca(ca), .cb(cb), .d(d), .q(q)
      );
  endcase
