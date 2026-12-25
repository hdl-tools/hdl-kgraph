// #440: two instance headers over one port list in a `case` generate do not parse; the
// balanced `localparam` under the same condition does, and keeps its alternative.
module top(input logic ca, cb, d, output logic q);
`ifdef RING
  localparam logic INSECURE = 1'b0;
`else
  localparam logic INSECURE = 1'b1;
`endif
  case (1)
    1:
`ifdef RING
      fast_leaf u (
`else
      leaf u (
`endif
        .ca(ca), .cb(cb), .d(d), .q(q)
      );
  endcase
endmodule
