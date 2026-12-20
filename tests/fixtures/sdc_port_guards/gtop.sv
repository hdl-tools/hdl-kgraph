// #283: one flop in clock a feeds a reader in clock b, a reader in the JTAG
// clock and a two-flop synchronizer in the JTAG clock. The SDC creates the
// JTAG clock only under `if {[llength [get_ports -quiet tck]] > 0}`.
module gtop(input logic ca, cb, tck, d, output logic qb, qt, st);
  logic dq, s1;
  always_ff @(posedge ca) dq <= d;
  always_ff @(posedge cb) qb <= dq;
  always_ff @(posedge tck) qt <= dq;
  always_ff @(posedge tck) begin s1 <= dq; st <= s1; end
endmodule
