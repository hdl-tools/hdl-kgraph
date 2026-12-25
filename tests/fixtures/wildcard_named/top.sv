// #720: `.*` beside connections by name, which it leaves out.
module cap (input logic c, rst_n, d, output logic q);
  always_ff @(posedge c or negedge rst_n)
    if (!rst_n) q <= 1'b0;
    else q <= d;
endmodule

module top (input logic c, ca, cb, i, output logic q, o_data, o_reset, o_ifdef, output logic [1:0] o_array);
  logic d, a, rst_n, ra;
  always_ff @(posedge c) d <= i;
  always_ff @(posedge ca) a <= i;
  always_ff @(posedge c) rst_n <= i;
  always_ff @(posedge ca) ra <= i;

  cap u_clock (.c(ca), .rst_n(ra), .*);                        // d from c to ca
  cap u_last (.*, .q(), .rst_n(ra), .c(ca));                   // the same
  cap u_data (.d(a), .q(o_data), .*);                          // a from ca to c
  cap u_reset (.rst_n(ra), .q(o_reset), .*);                   // ra from ca to c
  cap u_array [1:0] (.c(ca), .rst_n(ra), .q(o_array), .*);     // d from c to ca
  cap u_none (.q(), .*);
  cap u_ifdef (
`ifdef X
    .c(cb),                                                    // d from c to cb
`endif
    .q(o_ifdef),
    .*
  );
endmodule
