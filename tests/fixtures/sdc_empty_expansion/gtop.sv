// #278: one flop in clock a feeds a reader in clock b, a reader in clock c
// and a two-flop synchronizer in clock c. An SDC that declares only a and b
// asynchronous marks ca -> cb declared async and nothing else.
module gtop(input logic ca, cb, cc, d, output logic qb, qc, sc);
  logic dq, s1;
  always_ff @(posedge ca) dq <= d;
  always_ff @(posedge cb) qb <= dq;
  always_ff @(posedge cc) qc <= dq;
  always_ff @(posedge cc) begin s1 <= dq; sc <= s1; end
endmodule
