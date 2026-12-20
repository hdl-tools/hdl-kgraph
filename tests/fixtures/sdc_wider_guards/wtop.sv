// #295: one flop in clock a feeds a reader in clock b and, through the
// sub-module u_j, a reader and a two-flop synchronizer in the JTAG clock.
// The SDCs here create the JTAG clock under the guard forms #283 left unread.
module jsub(input logic tck, d, output logic qt, st);
  logic s1;
  always_ff @(posedge tck) qt <= d;
  always_ff @(posedge tck) begin s1 <= d; st <= s1; end
endmodule
module wtop(input logic ca, cb, tck, d, output logic qb, qt, st);
  logic dq;
  always_ff @(posedge ca) dq <= d;
  always_ff @(posedge cb) qb <= dq;
  jsub u_j(.tck(tck), .d(dq), .qt(qt), .st(st));
endmodule
