-- #478 in VHDL: any case, and in a generate statement.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is signal l_q : std_logic; begin
  process (ca) begin if rising_edge(ca) then l_q <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= l_q; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity other is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of other is signal a, s : std_logic; begin
  process (ca) begin if rising_edge(ca) then a <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then s <= a; end if; end process;
  q <= s;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity mid is port (ca, cb, d : in std_logic; q : out std_logic_vector(3 downto 0)); end entity;
architecture rtl of mid is begin
  S_Reg : entity work.Leaf port map (ca => ca, cb => cb, d => d, q => q(0));
  leaf : entity work.other port map (ca => ca, cb => cb, d => d, q => q(1));
  g : if true generate
    s_reg : entity work.leaf port map (ca => ca, cb => cb, d => d, q => q(2));
    leaf : entity work.other port map (ca => ca, cb => cb, d => d, q => q(3));
  end generate;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity clean is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of clean is begin
  leaf : entity work.other port map (ca => ca, cb => cb, d => d, q => q);
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d : in std_logic; q : out std_logic_vector(4 downto 0)); end entity;
architecture rtl of top is begin
  m : entity work.mid port map (ca => ca, cb => cb, d => d, q => q(3 downto 0));
  n : entity work.clean port map (ca => ca, cb => cb, d => d, q => q(4));
end architecture;
