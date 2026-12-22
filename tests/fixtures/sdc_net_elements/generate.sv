// #387, the issue's generate loop: g[0].on.u and g[2].on.u exist, g[1] does
// not; g:2:on:u:a_q waived g[0].on.u too.
module leaf(input logic ca, cb, d, output logic q);
  logic a_q;
  always_ff @(posedge ca) a_q <= d;
  always_ff @(posedge cb) q <= a_q;       // unsynchronized ca -> cb
endmodule
module top(input logic ca, cb, input logic [2:0] d, output logic [2:0] q);
  for (genvar i = 0; i < 3; i++) begin : g
    if (i != 1) begin : on
      leaf u(.ca(ca), .cb(cb), .d(d[i]), .q(q[i]));
    end else begin : off
      assign q[i] = d[i];
    end
  end
endmodule
