// #270: one flop in clock a feeds a reader in clock b and one in clock c.
// An SDC that declares a and b asynchronous leaves only ca -> cc listed.
module gtop(input logic ca, cb, cc, d, output logic qb, qc);
  logic dq;
  always_ff @(posedge ca) dq <= d;
  always_ff @(posedge cb) qb <= dq;
  always_ff @(posedge cc) qc <= dq;
endmodule
